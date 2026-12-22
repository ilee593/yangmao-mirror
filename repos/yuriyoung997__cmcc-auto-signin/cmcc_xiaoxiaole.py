"""
cmcc_xiaoxiaole.py —— 福建移动 BASS「消消乐」H5 小游戏（半自动）

原理（逆向自 bass-eliminateHappyH5/assets/main/index.js）：
  - getDailyPlayLimit → 每局拿一个一次性 playToken
  - playEnd 提交 {gameLevel, score, isOld, playToken}
    其中 gameLevel / score 是本地 AES-CBC 加密的明文数字：
      key = 8cc70bf2a955c6bf
      iv  = 1692bc56e8b783f4
      padding = ZeroPadding，密文前拼 9 位随机字母
  - score 其实是「星级」starCount，取值 0~3（3 星最高），不是分数！
  - gameLevel 是当前关卡号（本地 store 的 Level，初始 1）。

重要现实（别抱错期待）：
  1. 中奖是服务端抽奖池决定的，跟 score/level 无关。首抽必中已用掉，
     之后是概率抽奖，大概率「谢谢参与」。脚本只如实报告结果，不保证中奖。
  2. 服务端会校验 gameLevel 与账号进度、score 范围（<=3）。乱填会 -100 异常请求。
     所以 --level 要填账号真实到达的关卡号（可从抓包或 App 里看）。
  3. 每天游戏次数有限（用户实测约 5 次/天，接口 dayLimit 显示 100 但非真实可用）。
  4. 有全局频控：短时间多次调用会 -100「当前查询人数过多」。务必慢速。

依赖：pip install requests pycryptodome

用法：
  python cmcc_xiaoxiaole.py --dry-run --config configs_fj/4167.json   # 只读看次数
  python cmcc_xiaoxiaole.py --config configs_fj/4167.json --level 63 --times 5
  python cmcc_xiaoxiaole.py --config configs_fj/4167.json --level 63 --times 5 --gap 15

退出码（run_all.py 靠它判定成败并决定是否推送）：
  0 = 正常收尾，含「体力/次数用尽」这类预期内的停止
  1 = 真失败：配置错误、token 失效、取不到 playToken、连续异常失败
"""

import argparse
import base64
import json
import random
import string
import sys
import time
from datetime import datetime

import requests

try:
    from Crypto.Cipher import AES
except ImportError:
    print("缺少 pycryptodome，请先运行：python -m pip install pycryptodome", file=sys.stderr)
    sys.exit(1)

from common import (_swallow, account_configs, app_base, atomic_write_json, file_lock, known_dead,
                    load_json, record_award, setup_utf8)

setup_utf8()

BASE = app_base()
ASSIST_STATE = BASE / "gui_data" / "xxl_assist_state.json"


def save_xxl_state(key: str, patch: dict) -> None:
    """持久化单账号消消乐状态到 gui_data/xxl_state.json，供控制台展示。"""
    path = BASE / "gui_data" / "xxl_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path):
        data = load_json(path, default={})
        if not isinstance(data, dict):
            data = {}
        prev = data.get(key) if isinstance(data.get(key), dict) else {}
        merged = {**prev, **patch}
        data[key] = merged
        atomic_write_json(path, data)
HOST = "https://wap.fj.10086.cn"
API = HOST + "/bass-commonAreaServer/H5Api/eliminate/"
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148/wkwebview")
REFERER = "https://wap.fj.10086.cn/bass-eliminateHappyH5/"

# 逆向自 index.js toolsHelper 模块
AES_KEY = b"8cc70bf2a955c6bf"
AES_IV = b"1692bc56e8b783f4"


def aes_encode(plain: str) -> str:
    """等价 JS 的 toolsHelper.aesEncode：AES-CBC/ZeroPadding + 前拼 9 位随机字母。"""
    data = plain.encode("utf-8")
    pad = (16 - len(data) % 16) % 16
    data += b"\x00" * pad
    ct = AES.new(AES_KEY, AES.MODE_CBC, AES_IV).encrypt(data)
    prefix = "".join(random.choices(string.ascii_lowercase + string.digits, k=9))
    return prefix + base64.b64encode(ct).decode("ascii")


def make_session(token: str) -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    s.headers.update({
        "Authorization": "Bearer " + token,
        "User-Agent": UA,
        "Content-Type": "application/json;charset=UTF-8",
        "Origin": HOST,
        "Referer": REFERER,
        "Accept": "*/*",
    })
    return s


def post(s: requests.Session, path: str, body: dict = None, retries: int = 1) -> dict:
    """POST 调用，带 appId/timestamp。

    -100 不只是限流：体力耗尽 / 当日次数用完后，除 getDailyPlayLimit 外的接口
    都会返回「当前查询人数过多，请稍后再试」。这种情况重试毫无意义
    （实测 436 秒全烧在重试上），所以只对网络异常重试，-100 直接返回交给主循环判断。
    """
    body = dict(body or {})
    url = API + path
    j = {}
    for attempt in range(retries + 1):
        body["appId"] = "0"
        body["timestamp"] = str(int(time.time() * 1000))
        try:
            r = s.post(url, json=body, timeout=20)
            j = r.json()
        except Exception as e:
            if attempt < retries:
                time.sleep(6 + attempt * 6)
                continue
            return {"code": "-1", "msg": f"请求异常: {e}", "data": None}
        return j
    return j


def get_json(s: requests.Session, path: str, params: dict = None) -> dict:
    """消消乐的 GET 接口统一带 appId/timestamp。"""
    q = {"appId": "0", "timestamp": str(int(time.time() * 1000))}
    q.update(params or {})
    try:
        return s.get(API + path, params=q, timeout=20).json()
    except Exception as e:
        return {"code": "-1", "msg": f"请求异常: {e}", "data": None}


def show_limit(s: requests.Session) -> dict:
    """打印今日次数并返回整个响应（调用方要看 code 判定 token 是否失效）。"""
    j = post(s, "getDailyPlayLimit")
    d = j.get("data") or {}
    print(f"  今日已玩 {d.get('todayPlayCount')} 次 / dayLimit={d.get('dayLimit')} "
          f"reached={d.get('reachedLimit')}  code={j.get('code')}")
    return j


def current_level(s: requests.Session):
    """读账号真实关卡（indexInfo.gameLevel）。

    这个项目曾经写死 49/63，结果账号涨到 51/64 后还在反复上报旧关：
    次数照扣、关卡不动。真实客户端上报的是当前关，所以每次都现读。
    返回 (level, indexInfo响应)，读不到时 level 为 None。
    """
    j = get_json(s, "indexInfo")
    if str(j.get("code")) != "0000":
        return None, j
    lv = (j.get("data") or {}).get("gameLevel")
    return (int(lv) if lv else None), j


def mutual_assist() -> None:
    """用 configs_fj 下的多个号互相点「请好友助力」。

    实测：share/{taskId} 生成助力码 → 另一个号 help/{码} → 被助力方 +200 金币。
    服务端限制同一对号每月只能互点一次；再点会回「您本月已接受过TA的邀请」。
    成功过的「号对 + 月份」写进 gui_data/xxl_assist_state.json，下个月前直接跳过，
    不再白跑接口。截图里写「每天5次」是给 5 个不同好友的，自己两个号做不到。
    """
    confs = account_configs(BASE / "configs_fj")
    if len(confs) < 2:
        print("  - 多号互助力：至少需要两个福建账号，跳过")
        return
    sessions = []
    for f in confs:
        if known_dead(f):
            print(f"  {f.stem}：凭证今天已过期，不参与互助力")
            continue
        try:
            cfg = json.loads(f.read_text(encoding="utf-8"))
            token = cfg.get("bearer_token") or ""
            if token:
                sessions.append((f.stem, make_session(token)))
        except Exception:
            continue
    if len(sessions) < 2:
        print("  - 多号互助力：可用账号不足两个，跳过")
        return
    month = time.strftime("%Y-%m")

    def pair(a, b):
        return "|".join(sorted((a, b)))

    with file_lock(ASSIST_STATE):
        state = load_json(ASSIST_STATE, default={}) or {}
        changed = False
        print("\n多号互助力：")
        fresh_pairs = [
            (tag_a, tag_b)
            for i, (tag_a, _) in enumerate(sessions)
            for tag_b, _ in sessions[i + 1:]
            if state.get(pair(tag_a, tag_b)) != month
        ]
        no_fresh_month = not fresh_pairs
        if no_fresh_month:
            print("  - 本月所有号对都已互点过，每日5次额度刷新也用不上"
                  "（同一对号每月只能助力1次）")
        for owner, osess in sessions:
            others = [(h, hs) for h, hs in sessions if h != owner]
            pending = [(h, hs) for h, hs in others if state.get(pair(owner, h)) != month]
            pending_names = {h for h, _ in pending}
            if not no_fresh_month:
                for h, _ in others:
                    if h not in pending_names:
                        print(f"  - {h} 与 {owner} {month} 已互点，跳过")
            if not pending:
                continue
            sh = get_json(osess, "share/2")
            code = sh.get("data")
            if not code:
                print(f"  - {owner} 生成助力码失败: code={sh.get('code')} msg={sh.get('msg')!r}")
                continue
            for helper, hsess in pending:
                r = get_json(hsess, "help/" + str(code))
                msg = str(r.get("msg") or "")
                if str(r.get("code")) == "0000":
                    print(f"  ✓ {helper} 帮 {owner}（{owner} +200 金币）")
                    state[pair(owner, helper)] = month
                    changed = True
                elif "本月已接受过" in msg:
                    print(f"  - {helper} 与 {owner} 本月已互点过（服务端口径）")
                    state[pair(owner, helper)] = month
                    changed = True
                else:
                    print(f"  ✗ {helper} 帮 {owner}: code={r.get('code')} msg={msg!r}")
        if changed:
            atomic_write_json(ASSIST_STATE, state)


def do_coin_tasks(s: requests.Session) -> dict:
    """做金币任务，再把金币换成体力（爱心 id=12，200 金币/点）。

    taskType=1（好友助力）直接 doTask 会失败，由 mutual_assist() 用多号互点处理，这里跳过；
    taskType=2 是浏览/访问类，先 GET 任务页再 doTask；
    taskType=3（分享活动）实测 doTask 直接成功，可自动做。
    已 hasComplete 的任务一律跳过，服务端每周/每月重置后再做。
    """
    info = get_json(s, "getTaskInfo")
    if str(info.get("code")) != "0000":
        print(f"  金币任务读取失败: code={info.get('code')} msg={info.get('msg')!r}")
        return info
    tasks = (info.get("data") or {}).get("taskInfoList") or []
    if not tasks:
        print("  金币任务列表为空")
    done = 0
    for t in tasks:
        tid = t.get("id")
        name = t.get("taskName") or f"任务{tid}"
        if t.get("hasComplete"):
            print(f"  - 已完成「{name}」，跳过")
            continue
        ttype = int(t.get("taskType") or 0)
        if ttype == 1:
            print(f"  - 跳过「{name}」（必须好友真的点助力链接）")
            continue
        if ttype not in (2, 3):
            print(f"  - 跳过「{name}」（未知任务类型 {ttype}）")
            continue
        # 浏览类先真的打开一次任务页；分享类实测 doTask 直接算完成
        if ttype == 2:
            url = t.get("taskUrlHf") or t.get("taskUrlYjt") or t.get("taskUrlWx")
            if url:
                try:
                    s.get(url, timeout=20, allow_redirects=True)
                except Exception as exc:
                    _swallow("xiaoxiaole.task_browse", exc)
        r = post(s, "doTask", {"id": tid})
        ok = str(r.get("code")) == "0000"
        print(f"  {'✓' if ok else '✗'} {name}  +{t.get('gainGold') or 0} 金币"
              + ("" if ok else f"  code={r.get('code')} msg={r.get('msg')!r}"))
        done += int(ok)

    # 换体力：先刷新金币，再按商店里 id=12（道具爱心）的实际价格买
    info2 = get_json(s, "getTaskInfo")
    gold = int((info2.get("data") or {}).get("gold") or 0)
    store = get_json(s, "getStoreInfo")
    props = (store.get("data") or {}).get("propInfoList") or []
    prop = next((p for p in props if int(p.get("propType") or 0) == 12), None)
    if not prop:
        print(f"  商店里没有体力道具，金币 {gold} 保留。")
        return info
    cost = int(prop.get("costGold") or 200)
    bought = 0
    while gold >= cost and bought < 20:  # 商店标注每日最多 20 次
        r = post(s, "exchangeProp", {"id": prop.get("id")})
        if str(r.get("code")) != "0000":
            print(f"  兑换体力失败: code={r.get('code')} msg={r.get('msg')!r}")
            break
        gold -= cost
        bought += 1
    print(f"  金币任务完成 {done} 项，兑换体力 {bought} 点（{cost} 金币/点），剩余金币 {gold}。")
    info["_summary"] = {"gold": gold, "exchanged": bought, "tasks_done": done}
    return info


def prize_name(data) -> str:
    if not isinstance(data, dict):
        return ""
    return data.get("prizeName") or ""


def main() -> int:
    ap = argparse.ArgumentParser(description="福建移动消消乐（半自动，慢速少量）")
    ap.add_argument("--config", default="configs_fj/4167.json", help="账号配置 json")
    ap.add_argument("--dry-run", action="store_true", help="只读看次数，不玩游戏")
    ap.add_argument("--tasks", action="store_true",
                    help="先做金币任务，再把金币自动换成体力（200 金币/点）")
    ap.add_argument("--skip-mutual", action="store_true",
                    help="做任务时跳过多号互助力（默认会互点，每月每对号一次）")
    ap.add_argument("--detect-level", action="store_true",
                    help="兼容旧用法；现在每次都会自动读 indexInfo 的真实关卡")
    ap.add_argument("--level", type=int, default=None,
                    help="只在读不到真实关卡时使用的兜底关卡号（不要日常填）")
    ap.add_argument("--star", type=int, default=3, choices=[0, 1, 2, 3],
                    help="星级 score，0~3，默认 3（满星）")
    ap.add_argument("--times", type=int, default=5, help="本次玩几局，默认 5（--times 0 只做任务/兑换）")
    ap.add_argument("--auto-times", action="store_true",
                    help="玩到今日次数/体力用完为止，忽略 --times；金币换来的额外体力也能用掉")
    ap.add_argument("--gap", type=int, default=12, help="每局间隔秒数，默认 12（防频控）")
    args = ap.parse_args()

    cfg_path = BASE / args.config
    if not cfg_path.exists():
        print(f"找不到配置：{cfg_path}")
        return 1
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"配置解析失败：{cfg_path}\n  {e}")
        return 1
    token = cfg.get("bearer_token", "")
    if not token:
        print("配置里 bearer_token 为空")
        return 1

    s = make_session(token)
    print(f"账号配置: {args.config}")
    print("=" * 56)

    coin_summary = {}
    if args.tasks:
        print("\n金币任务 / 体力兑换：")
        if not args.skip_mutual:
            mutual_assist()
        coin_res = do_coin_tasks(s)
        coin_summary = (coin_res or {}).get("_summary") or {}

    lim0 = show_limit(s)
    if str(lim0.get("code")) == "401" or "未登陆" in str(lim0.get("msg") or ""):
        # 必须在游戏循环前拦住：--auto-times 读到空数据时体力为 0，会先命中
        # 「体力已用完」的 soft_stop 并以退出码 0 结束，把一个 401 死号报成成功。
        print("  token 失效（401），请更新该号 bearer_token。")
        return 1
    lim0_d = lim0.get("data") or {}
    today_play = lim0_d.get("todayPlayCount")
    reached_limit = bool(lim0_d.get("reachedLimit"))

    # 每次都现读真实关卡。写死关卡会导致「次数扣了、关卡不动」——
    # 项目早期 49/63 用了一阵，账号涨到 51/64 后就是这么废掉几天次数的。
    detected, home = current_level(s)
    hd = (home.get("data") or {}) if isinstance(home, dict) else {}
    stamina = hd.get("physicalPower")
    gold = hd.get("gold") if hd.get("gold") is not None else coin_summary.get("gold")
    exchanged = coin_summary.get("exchanged", 0)
    today_str = time.strftime("%Y-%m-%d")

    if detected is not None:
        print(f"  当前真实关卡: {detected}（indexInfo.gameLevel）")
    elif str(home.get("code")) != "0000":
        print(f"  读取真实关卡失败: code={home.get('code')} msg={home.get('msg')!r}")

    def _persist(rounds_list):
        patch = {
            "phone": str(cfg.get("phone") or ""),
            "level": detected if detected is not None else args.level,
            "stamina": stamina,
            "today_play": today_play,
            "reached_limit": reached_limit,
            "gold": gold,
            "exchanged": exchanged,
            "day": today_str,
            "updated": time.strftime("%Y-%m-%d %H:%M"),
        }
        if rounds_list:
            existing = load_json(BASE / "gui_data" / "xxl_state.json", default={}) or {}
            prev_acc = existing.get(cfg_path.stem) if isinstance(existing, dict) else None
            prev_rounds = (prev_acc.get("last_rounds") or []) if (isinstance(prev_acc, dict) and prev_acc.get("day") == today_str) else []
            patch["last_rounds"] = (prev_rounds + rounds_list)[-10:]
        save_xxl_state(cfg_path.stem, patch)

    if args.dry_run:
        print("\n--dry-run：仅查看，未玩游戏。")
        if str(lim0.get("code")) == "0000":
            _persist([])
        return 0 if str(lim0.get("code")) == "0000" else 1

    level = detected if detected is not None else args.level
    if level is None:
        # 服务端关卡接口偶发失败时，用最近 3 天内的缓存关卡兜底。
        # 超过 3 天不相信缓存（关卡可能涨了很多，拿旧关上报会白扣次数）。
        cached = load_json(BASE / "gui_data" / "xxl_state.json", default={}) or {}
        rec = cached.get(cfg_path.stem) if isinstance(cached, dict) else None
        if isinstance(rec, dict):
            try:
                rec_day = datetime.strptime(rec.get("day", ""), "%Y-%m-%d").date()
                fresh = (datetime.now().date() - rec_day).days <= 3
            except Exception:
                fresh = False
            lv = rec.get("level")
            if fresh and isinstance(lv, int) and lv > 0:
                level = lv
                print(f"  读不到服务端关卡，用 {rec.get('day')} 的缓存关卡 {lv} 兜底（仅 3 天内有效）。")
    if level is None:
        print("  读不到真实关卡，缓存也过期/缺失，也没有 --level 兜底 —— 本轮不猜关卡，避免白扣次数。")
        return 1
    # --times 是硬上限；新号用金币换的体力会让当日可玩次数超过 5，
    # --auto-times 时改成玩到体力/次数自然用完，30 只是防止脚本卡死的兜底。
    max_rounds = 30 if args.auto_times else args.times
    times_desc = "自动（玩到不能玩）" if args.auto_times else str(args.times)
    print(f"\n参数: level={level}  star={args.star}  times={times_desc}  gap={args.gap}s")
    print("提示: 中奖由服务端抽奖池决定，脚本不保证中奖；首抽大奖通常已用掉。\n")

    got = 0
    played = 0
    rounds = []
    fail_streak = 0
    hard_fail = False   # 真失败（token/网关/参数），退出码 1
    soft_stop = False   # 预期内收尾（体力或次数用尽），退出码 0
    for i in range(max_rounds):
        if args.auto_times and isinstance(stamina, int) and stamina <= 0:
            print(f"[{i + 1}] 体力已用完，停止（今日已玩 {today_play} 次）。")
            soft_stop = True
            break
        # 每局都现读关卡：上一局通关会 +1，写死关卡正是之前卡住的原因
        lv_now, home_now = current_level(s)
        if lv_now is not None:
            level = lv_now
            detected = lv_now
            hd_now = (home_now.get("data") or {}) if isinstance(home_now, dict) else {}
            if hd_now.get("physicalPower") is not None:
                stamina = hd_now.get("physicalPower")
            if hd_now.get("gold") is not None:
                gold = hd_now.get("gold")
            print(f"  本局关卡: {level}")
        # 每局重新取一次性 token
        lim = post(s, "getDailyPlayLimit")
        ld = lim.get("data") or {}
        if ld.get("todayPlayCount") is not None:
            today_play = ld.get("todayPlayCount")
        lcode = str(lim.get("code"))
        if lcode == "401":
            print(f"[{i + 1}] token 失效（401），停止。请更新该号 bearer_token。")
            hard_fail = True
            break
        if ld.get("reachedLimit"):
            print(f"[{i + 1}] 今日次数已用完，停止。")
            reached_limit = True
            soft_stop = True
            break
        if lcode != "0000":
            print(f"[{i + 1}] 取 playToken 失败：code={lcode} {lim.get('msg')}，停止。")
            hard_fail = True
            break
        play_token = ld.get("playToken", "")
        if not play_token:
            print(f"[{i + 1}] 未拿到 playToken，停止。")
            hard_fail = True
            break

        round_level = level
        body = {
            "gameLevel": aes_encode(str(level)),
            "score": aes_encode(str(args.star)),
            "isOld": False,
            "playToken": play_token,
        }
        r = post(s, "playEnd", body)
        code = str(r.get("code", ""))
        pn = prize_name(r.get("data"))
        # 服务端会把「谢谢参与」当 prizeName 回传，不能算中奖、更不能进台账
        won = bool(pn) and "谢谢参与" not in pn
        if code == "0000":
            played += 1
            if isinstance(today_play, int):
                today_play += 1
            if isinstance(stamina, int) and stamina > 0:
                stamina -= 1
            fail_streak = 0
            rounds.append({
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "level": round_level,
                "star": args.star,
                "prize": pn or "谢谢参与",
                "won": won,
            })
            if won:
                got += 1
                print(f"[{i + 1}] ✓ 完成  level={level} star={args.star}  →  中奖：{pn}")
                # 中了就进「到账台账」，和转盘/领奖同一个口径
                record_award(cfg.get("phone") or "", "消消乐", pn)
            else:
                print(f"[{i + 1}] ✓ 完成  level={level} star={args.star}  →  未中奖（谢谢参与）")
            # 关卡必须真的往前走，否则说明又在打旧关，继续跑只是白扣次数
            time.sleep(1)
            new_level, home_after = current_level(s)
            if new_level is not None:
                hd_after = (home_after.get("data") or {}) if isinstance(home_after, dict) else {}
                if hd_after.get("physicalPower") is not None:
                    stamina = hd_after.get("physicalPower")
                if hd_after.get("gold") is not None:
                    gold = hd_after.get("gold")
                if new_level > level:
                    print(f"    关卡推进 {level} → {new_level}")
                    level = new_level
                    detected = new_level
                else:
                    print(f"    关卡没动（仍是 {new_level}）——这次上报被判成旧关，"
                          f"先停，不再消耗今天的次数。")
                    soft_stop = True
                    break
        else:
            fail_streak += 1
            msg = str(r.get("msg") or "")
            print(f"[{i + 1}] ✗ code={code} msg={msg!r}")
            # 服务端对体力不足有明确文案，命中就直接收手，别再试探
            if "体力" in msg or "次数" in msg:
                print(f"    体力/次数不足，直接停止（今日已玩 {ld.get('todayPlayCount')} 次）。")
                if "体力" in msg:
                    stamina = 0
                if "次数" in msg:
                    reached_limit = True
                soft_stop = True
                break
            if code == "401":
                print("    token 失效（401），停止。请更新该号 bearer_token。")
                hard_fail = True
                break
            # 其它 -100：连续两次拿不到结果也停，继续跑只是白烧次数
            if fail_streak >= 2:
                print(f"    连续 {fail_streak} 局失败（{code}）——大概率次数用完或网关在拦，"
                      f"提前停止，剩余局数不再消耗。")
                hard_fail = True
                break

        if i < max_rounds - 1:
            time.sleep(args.gap + random.uniform(-1, 2))

    print("\n" + "=" * 56)
    print(f"本次实际提交 {played} 局（目标 {times_desc}），中奖 {got} 次。")
    # 收尾查奖品（需带 queryMonth，格式 YYYY-MM）
    month = time.strftime("%Y-%m")
    pr = post(s, "getMyPrizeList", {"queryMonth": month})
    plist = pr.get("data") or []
    if isinstance(plist, list) and plist:
        print("当前奖品：")
        for x in plist:
            print(f"  - {x.get('prizeName')}  status={x.get('status')} 到期={x.get('expireDate')}")
    else:
        print(f"奖品查询：code={pr.get('code')} msg={pr.get('msg')!r}")
    print(f"@@XXL_PLAYED {played}")
    if str(lim0.get("code")) == "0000" or played > 0:
        _persist(rounds)

    if hard_fail:
        return 1
    if args.times == 0:          # --tasks 单独跑：只做任务/兑换，不算游戏失败
        return 0
    if played == 0 and not soft_stop:
        print("一局都没提交成功，且不属于体力/次数用尽 —— 记为失败。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
