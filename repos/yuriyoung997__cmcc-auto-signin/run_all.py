"""
run_all.py —— 多账号批量运行器

  qwhdhub 平台  →  configs/*.json      用 cmcc_sign.py 执行
  BASS 平台     →  configs_fj/*.json   用 cmcc_fj.py  执行
  全球通        →  configs/*.json      用 cmcc_qqt.py 执行（仅 account_type=global）
  福建砍价助力  →  configs_fj/*.json   用 cmcc_cut.py 执行（仅配了 cut_bearer_token）
  福建天天打卡  →  configs_fj/*.json   用 cmcc_fj_clock.py 执行（Bearer 与砍价同源）

用法：
    python run_all.py                    # 两个平台全部执行
    python run_all.py --dry-run          # 全部只读检查
    python run_all.py --platform qwhd    # 只跑 qwhdhub
    python run_all.py --platform bass    # 只跑 BASS
    python run_all.py --platform qqt     # 只跑全球通（显式标记 global 的账号）
    python run_all.py --fj-clock         # 顺带跑福建天天打卡
    python run_all.py --delay 900        # 每个号之间随机等待（会退回串行）
    python run_all.py --extra="--roll"   # 给 BASS 脚本追加参数（值以 -- 开头，必须用 =）
    python run_all.py --log logs/daily.log   # 同时写一份按天轮转的日志
"""

import argparse
import datetime
import io
import json
import os
import random
import re
import ssl
import subprocess
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

import region

from common import (RotatingLog, Tee, RESULT_MARK, account_configs, app_base, atomic_write_json, child_cmd, file_lock,
                    collect_notify_settings, load_awards,
                    load_json, load_policy, notify, notify_credentials, notify_once, parse_result,  # noqa: F401  测试用 mock.patch.object 按字符串引用 run_all.notify，须保留
                    stats_key, update_json, script_path)   # 导入即固定 UTF-8 输出

BASE = app_base()


def _gui_path(name: str) -> Path:
    return BASE / "gui_data" / name


# 这一轮里「凭证过期」的账号。它们不是真的执行失败，只是票过期了，
# 汇总成一条通知就行；每小时一轮的每日奖励任务不该一小时骂一次。
TOKEN_DEAD_ACCOUNTS = []
_CREDENTIAL_OBSERVATIONS = {}
_CREDENTIAL_SKIPS = {}
_TOKEN_DEAD_LOCK = threading.Lock()


def note_token_dead(name: str, key=None):
    with _TOKEN_DEAD_LOCK:
        if name and name not in TOKEN_DEAD_ACCOUNTS:
            TOKEN_DEAD_ACCOUNTS.append(name)
        if key is not None:
            _CREDENTIAL_OBSERVATIONS[key] = name


def _credential_key(script: Path, conf: Path) -> str:
    if script.name == "cmcc_doumi.py":
        platform, kind = "doumi", "app_token"
    elif script.name == "cmcc_qqt.py":
        platform, kind = "qqt", "access_token"
    elif script.name == "cmcc_coc.py":
        platform, kind = "coc", "user_token"
    elif script.name == "cmcc_cut.py":
        platform, kind = "cut", "bearer_token"
    elif script.name == "cmcc_fj_clock.py":
        platform, kind = "fjclock", "bearer_token"
    elif conf.parent in (PLATFORMS["bass"]["dir"], BASE / "configs_fj"):
        platform, kind = "bass", "bearer_token"
    else:
        platform, kind = "qwhd", "app_token"
    if script.name == "cmcc_voucher.py":
        kind = "voucher_uid"
    return f"credential:{platform}:{kind}:{conf.resolve()}"


# Legacy activity scripts print these lines after an authenticated request succeeds.
_CREDENTIAL_SUCCESS = {
    "cmcc_sign.py": r"活动会话建立成功",
    "cmcc_wed.py": r"活动会话建立成功",
    "cmcc_seckill.py": r"活动会话建立成功",
    "cmcc_zhangzhou.py": r"活动会话建立成功",
    "cmcc_luck.py": r"(?m)^  账号 .*   剩余次数 ",
    "cmcc_xunbao.py": r"(?m)^  进度：第 ",
    "cmcc_xiaoxiaole.py": r"(?m)^  当前真实关卡:",
    "cmcc_voucher.py": r"(?m)^券池 [0-9]+ 张",
}


def _credential_recovered(script: Path, output: str) -> bool:
    result = parse_result(output) or {}
    if script.name == "cmcc_fj.py":
        return (result.get("token") == "ok"
                and (result.get("fodder") is not None or "sign_cycle" in result))
    if script.name in ("cmcc_sign.py", "cmcc_doumi.py", "cmcc_qqt.py", "cmcc_coc.py", "cmcc_cut.py", "cmcc_fj_clock.py") and result.get("token") == "ok":
        return True
    signal = _CREDENTIAL_SUCCESS.get(script.name)
    return bool(signal and re.search(signal, output))


# 标记「凭证过期」必须收紧：common.TOKEN_DEAD 里「未登录」「过期」这类宽泛词
# 会把「活动未报名」「奖励已过期」「今日未登录过」等业务提示也当成票失效，
# 结果整个号当天被 known_dead 全部跳过（实测 5693 的环闽就是这么没跑的）。
# 只有下面这些**明确单点失效**的信号才算。
_CREDENTIAL_DEAD = re.compile(
    r"(\"token\"\s*:\s*\"expired\""          # cmcc_sign 的 @@RESULT
    r"|FAILED APP登录状态已过期"             # appTokenLogin 真失败
    r"|app_token\s*失效"
    r"|access_token\s*失效"
    r"|bearer_token\s*失效"
    r"|token\s*失效[（(]?401"
    r"|请重新抓包更新(?:该号)?(?:app_?token|bearer|凭证)?)",
    re.I)


def credential_dead(text: str) -> bool:
    """只认明确的凭证失效信号，避免业务提示里的「过期/未登录」误伤整个号。"""
    return bool(_CREDENTIAL_DEAD.search(text or ""))


# ---- 凭证过期的号：今天不再反复请求 ----
# 记 {配置文件: 配置修改时间 + 日期}。配置文件没变（还没重新导入 HAR）且仍是同一天，
# 后续环节、整点任务、状态刷新都直接跳过；导入新凭证后修改时间变了自动恢复，
# 隔天第一次运行也会重新探测一次，防止服务端偶发 401 把号永久跳过。

def _dead_path() -> Path:
    return _gui_path("dead_tokens.json")


def _dead_key(conf: Path) -> str:
    return f"{conf.parent.name}/{conf.name}"


def _conf_mtime(conf: Path):
    try:
        return conf.stat().st_mtime
    except OSError:
        return None


def known_dead(conf: Path) -> bool:
    rec = (load_json(_dead_path(), {}) or {}).get(_dead_key(conf))
    if not isinstance(rec, dict):
        return False
    mtime = _conf_mtime(conf)
    return (mtime is not None and rec.get("mtime") == mtime
            and rec.get("date") == datetime.date.today().isoformat())


def _set_dead(conf: Path, mtime, dead: bool):
    key = _dead_key(conf)
    if not dead and key not in (load_json(_dead_path(), {}) or {}):
        return          # 绝大多数情况：没过期也没记录，不碰磁盘

    def upd(d):
        if dead and mtime is not None:
            d[key] = {"mtime": mtime, "date": datetime.date.today().isoformat()}
        else:
            d.pop(key, None)
    try:
        update_json(_dead_path(), upd, {})
    except Exception as e:
        print(f"[死号标记] 写入失败（不影响本轮）：{type(e).__name__}: {e}")


def token_dead_notice(accounts) -> tuple:
    """凭证过期的通知文案。一条说清「哪些号 + 怎么做」，不逐号发。"""
    who = "、".join(accounts)
    return ("移动签到：凭证过期",
            "以下账号的登录凭证已过期，签到/抽奖/寻宝都会跳过：\n  " + who +
            "\n\n处理：手机抓包 → App 里打开「签到领流量」和「优惠专区」各停留几秒"
            " → 导出 HAR → 控制台「凭证与账号」导入。\n"
            "（凭证寿命实测约 1 小时，抓完请尽快导入）")


def today_finished(awards=None, runs=None, today=None, results=None, dry_run=False) -> bool:
    """今天是否已经干完活了——用来决定凭证过期要不要打扰用户。

    用户的规则：**做完了就直接发总结，当天 token 过期也别再发通知**。
    所以判据要看真实收益/真实执行，而不是「有没有失败」：

      · 本轮或今天有到账收益（哪怕只是追剧领的一张券）→ 算做完；
      · 有「非只读」的成功执行（签到/抽奖/寻宝/拓展等）→ 也算做完；
      · 只有「刷新状态」「只读检查」「dry-run」「查询/配置」成功 → **不算**，
        这类动作票过期照样 ok，拿它当判据会把「一大早就全军覆没」误判成做完。

    results 是本轮 [(key, name, ok, sec)]：run_all 自己不写 runs.json（那是
    dashboard 在子进程结束后记的），所以刚跑完的成功必须直接传进来才算数。
    awards/runs/today/results 都可注入，便于测试；不传就读真实数据。
    """
    today = today or datetime.date.today().isoformat()
    awards = load_awards() if awards is None else awards
    for r in awards or []:
        if str(r.get("at", "")).startswith(today) and not r.get("ignored"):
            return True

    # 本轮刚跑成功的真实任务（排除只读/查询/配置类 action）
    # dry-run 只读检查即便 ok 也不算——票过期时它照样能过，不能拿来证明干完活。
    if not dry_run:
        for key, _name, ok, _sec in results or []:
            if ok and str(key) not in ("check", "dryrun", "query", "config"):
                return True

    runs = load_json(_gui_path("runs.json"), default=[]) if runs is None else runs
    readonly_marks = ("只读", "dry-run", "查询", "配置", "刷新全部账号状态")
    for r in runs or []:
        if not str(r.get("ts", "")).startswith(today) or not r.get("ok"):
            continue
        label = str(r.get("label", ""))
        if any(m in label for m in readonly_marks):
            continue
        return True
    return False


# 消消乐当天运行记录：11:45 的 MobileSignIn 单独跑消消乐，每小时的 MobileDailyReward
# 单独跑寻宝（强制 xxl=False）。寻宝的「参与消消乐换骰子」任务需要知道今天有没有跑过
# 消消乐，跨进程只能靠这个文件，不能只看本轮 results。
def _xxl_daily_path() -> Path:
    return _gui_path("xxl_daily_state.json")


def all_tiers_claimed(account: str) -> bool:
    """今天三档饲料（150/250/350）是否都已领到手。

    档位之间要隔 60 分钟，全领完至少要约 3 小时。用户要求先把饲料领完
    再一次性喂，而不是到点就先喂一部分，所以喂养必须等这个条件。
    """
    st = load_json(_gui_path("daily_state.json"), default={}) or {}
    today = datetime.date.today().isoformat()
    acc = st.get(account) or {}
    if acc.get("tiers_date") != today:
        return False
    tiers = acc.get("tiers") or []
    return len(tiers) >= 3 and all(
        str(t.get("status") or "").upper() == "RECEIVED" for t in tiers[:3])


def feed_due(pol: dict, account: str) -> bool:
    """今天这一轮要不要自动喂养。

    三个条件：过了策略指定的最早时间、三档饲料今天已全部领到手、今天还没喂过。
    最后一条防的是计划任务「错过补跑」再触发一次，白烧 250×N 饲料。
    """
    try:
        hour = int(pol.get("feed_hour"))
    except Exception:
        return False
    if datetime.datetime.now().hour < hour:
        return False
    if not all_tiers_claimed(account):
        return False
    st = load_json(_gui_path("feed_state.json"), default={}) or {}
    today = datetime.date.today().isoformat()
    account_state = (st.get("accounts") or {}).get(account) or {}
    return st.get("date") != today and account_state.get("date") != today


def mark_mail_needed(accounts) -> None:
    """票失效时打标记，邮箱监听只在看到这个标记后才去收 HAR。

    账号列表取**并集**：先发现 3239 失效、后一轮才发现 4167 失效时，
    旧实现会把 3239 覆盖掉，提醒里就只剩一个号，另一个号白等一整天。
    """
    def mutate(prev):
        merged = list(dict.fromkeys(list(prev.get("accounts") or []) + list(accounts or [])))
        prev["needed"] = True
        prev["at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        prev["accounts"] = merged

    update_json(_gui_path("mail_need.json"), mutate, default={}, indent=1)


def mark_today_done() -> None:
    """今天所有任务都跑顺了：邮箱监听就不必再查。"""
    path = _gui_path("today_done.json")
    atomic_write_json(path, {"date": datetime.date.today().isoformat()}, indent=1)


def should_mark_done(platform: str, good: int, total: int) -> bool:
    """这一轮跑完，算不算「今天的活儿已经干完」。

    `--platform none`（只跑消消乐 / 寻宝这类）没碰签到，不能算：
    一旦写了 today_done，mail_watch 会一整天认为「没事干」，
    11:40 发来的 HAR 再也导不进来，中午的签到和秒杀就全空。
    """
    if total <= 0 or good != total:
        return False
    return str(platform or "") != "none"


def mark_fed(account: str) -> None:
    now = datetime.datetime.now()

    def mutate(st):
        st.setdefault("accounts", {})[account] = {
            "date": now.date().isoformat(),
            "at": now.strftime("%H:%M:%S"),
        }

    update_json(_gui_path("feed_state.json"), mutate)


def mark_xxl_ran(names) -> None:
    """记下今天哪些号真的跑过消消乐（成功才算），给寻宝上报任务用。

    11:45 那轮跑消消乐、每小时那轮跑寻宝，是两个独立进程；寻宝要判断
    「本号今天有没有玩过消消乐」只能读这个文件。写成功过的号，失败的不记。
    """
    ok = [str(n) for n in (names or []) if n]
    if not ok:
        return
    path = _xxl_daily_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    old = load_json(path, default={}) or {}
    today = datetime.date.today().isoformat()
    accounts = list(old.get("accounts") or []) if old.get("date") == today else []
    for n in ok:
        if n not in accounts:
            accounts.append(n)
    atomic_write_json(path, {
        "date": today,
        "accounts": accounts,
        "at": datetime.datetime.now().strftime("%H:%M:%S"),
    }, indent=1)


def xxl_ran_today(name=None) -> bool:
    """今天有没有真跑过消消乐。name 给了就查该号，不给则查任意号。"""
    st = load_json(_xxl_daily_path(), default={}) or {}
    if st.get("date") != datetime.date.today().isoformat():
        return False
    accounts = st.get("accounts") or []
    if name is None:
        return bool(accounts)
    return _account_recorded(name, accounts)


def _account_recorded(name, accounts) -> bool:
    if name in accounts:
        return True
    # 配置名与脚本回传名可能一个尾号一个全号，做一次宽松匹配
    tail = str(name)[-4:]
    return any(str(a)[-4:] == tail for a in accounts)

PLATFORMS = {
    "qwhd": {
        "name": "qwhdhub (wx.10086.cn)",
        "dir": BASE / "configs",
        "script": script_path("cmcc_sign.py"),
        "id_field": "phone",
    },
    "bass": {
        "name": "BASS (wap.fj.10086.cn)",
        "dir": BASE / "configs_fj",
        "script": script_path("cmcc_fj.py"),
        "id_field": "phone",
    },
    "doumi": {
        # 移动爱购 AI豆苗养成记：与 qwhd 共用 configs/（同一张 app_token 当 ticket），
        # 默认不进 all，避免每次签到都重复请求；用 --doumi 或 --platform doumi 单独跑。
        "name": "AI豆苗养成记 (dev.coc.10086.cn)",
        "dir": BASE / "configs",
        "script": script_path("cmcc_doumi.py"),
        "id_field": "phone",
    },
    "qqt": {
        # 全球通签到：与 qwhd 共用 configs/，但凭证是独立的 qqt_access_token。
        # 默认不进 all，只有显式 --qqt / --platform qqt 才跑，且跳过没配凭证的账号。
        "name": "全球通签到 (qqt.cmicrwx.cn)",
        "dir": BASE / "configs",
        "script": script_path("cmcc_qqt.py"),
        "id_field": "phone",
    },
    "coc": {
        # COC 7日打卡分佣：与 qwhd 共用 configs/，凭证是独立的 coc_user_token
        # （App 内 COC 活动页登录下发，约 30 分钟过期）。默认不进 all。
        "name": "COC 7日打卡 (dev.coc.10086.cn)",
        "dir": BASE / "configs",
        "script": script_path("cmcc_coc.py"),
        "id_field": "phone",
    },
    "coclucky": {
        # COC 幸运三日签（taskId 3157）：与 7日打卡共用 configs/ 和 coc_user_token，
        # 但走 coc3/cmpp-manage 明文接口、靠 phone 头鉴权，不抽奖。默认不进 all。
        "name": "COC 幸运三日签 (dev.coc.10086.cn)",
        "dir": BASE / "configs",
        "script": script_path("cmcc_coc.py"),
        "id_field": "phone",
    },
    "cut": {
        # 福建「天天抽立减券」砍价/助力：与 BASS 共用 configs_fj/，
        # 凭证是独立的 cut_bearer_token（BASS H5 Bearer，短寿命）。默认不进 all。
        "name": "福建砍价助力 (wap.fj.10086.cn)",
        "dir": BASE / "configs_fj",
        "script": script_path("cmcc_cut.py"),
        "id_field": "phone",
    },
    "fjclock": {
        # 福建「天天打卡」：同样跑在 configs_fj/，Bearer 与砍价同源
        # （fj_clock_bearer_token 没配时回落到 cut_bearer_token）。默认不进 all。
        "name": "福建天天打卡 (wap.fj.10086.cn)",
        "dir": BASE / "configs_fj",
        "script": script_path("cmcc_fj_clock.py"),
        "id_field": "phone",
    },
    "zhangzhou": {
        # 漳州专属·山海漳州翻卡：与 qwhd 共用 configs/ 和 app_token（换 qwhdhub 会话）。
        # 进 all，但只挑已识别为漳州（0596）的号；活动过了结束日期整个平台不跑
        # （见 region.ACTIVITIES）。排在 qwhd 后面，票失效的号已被 qwhd 标记、不会重复请求。
        "name": "漳州专属·山海漳州翻卡 (wx.10086.cn)",
        "dir": BASE / "configs",
        "script": script_path("cmcc_zhangzhou.py"),
        "id_field": "phone",
    },
}

MAX_WORKERS = 4
# 平台/活动之间的并发度；子进程总数另有全局上限，避免顶层并行后进程爆炸。
MAX_PARALLEL_JOBS = 6
MAX_RUNNING_SCRIPTS = MAX_WORKERS * 2
_RUN_SCRIPT_SLOTS = threading.BoundedSemaphore(MAX_RUNNING_SCRIPTS)


def _known_regions() -> dict:
    """手机号 → (省, 市)。地区只在全国签到配置里（抓包导入写入），福建活动配置按号码借用。"""
    out = {}
    d = BASE / "configs"
    if not d.exists():
        return out
    for f in account_configs(d):
        cfg = load_json(f, {}) or {}
        if isinstance(cfg, dict) and cfg.get("phone") and region.of_config(cfg)[0]:
            out[str(cfg["phone"])] = region.of_config(cfg)
    return out


def _offline(key: str) -> bool:
    """活动今天不开（策略包停用 / 不在开放日期）就打印原因并返回 True。"""
    why = region.offline(key)
    if why:
        print(f"[{region.activity(key).get('name') or key}] {why}，跳过")
    return bool(why)


def select_region_confs(key: str, confs) -> tuple[list, list]:
    """按账号地区挑出能参加这个活动的账号，返回 (要跑的, 跳过说明)。

    活动面向哪里登记在 region.ACTIVITIES：全国活动全收；地区活动只收对得上的号；
    地区还没识别的号：全国 / 全省活动照跑（交给服务端判）；地市活动不盲试，
    等抓包识别出地区再自动加入（region.auto_gate）。
    """
    known = None
    keep, skipped = [], []
    for c in confs:
        cfg = load_json(c, {}) or {}
        if not isinstance(cfg, dict):
            keep.append(c)
            continue
        if not region.of_config(cfg)[0] and cfg.get("phone"):
            if known is None:
                known = _known_regions()
            prov, city = known.get(str(cfg["phone"]), ("", ""))
            cfg = {**cfg, "province_code": prov, "city_code": city}
        ok, why = region.auto_gate(key, cfg)
        if ok:
            keep.append(c)
        else:
            skipped.append(f"{Path(c).stem}：{why}")
    return keep, skipped


def select_qqt_confs(confs) -> list:
    """筛出可跑全球通的账号：显式标记 global 且配了 qqt 独立凭证。

    旧账号没有 account_type 字段，按普通账号处理，永远不进这里；
    普通账号即使有 qqt_access_token 也不允许跑全球通任务。
    """
    out = []
    for c in confs:
        cfg = load_json(c, {}) or {}
        if not isinstance(cfg, dict):
            continue
        if str(cfg.get("account_type") or "") != "global":
            continue
        if not str(cfg.get("qqt_access_token") or "").strip():
            continue
        out.append(c)
    return out


def select_coc_confs(confs) -> list:
    """筛出可跑 COC 7日打卡的账号：配置里有 coc_user_token 才进。

    User-Token 来自 App 内 COC 活动页登录、约 30 分钟过期，且不能用 app_token
    代替（返回 40 无权限），所以没配就是跳过，不启动必然失败的子进程。
    """
    out = []
    for c in confs:
        cfg = load_json(c, {}) or {}
        if isinstance(cfg, dict) and str(cfg.get("coc_user_token") or "").strip():
            out.append(c)
    return out


def select_cut_confs(confs) -> list:
    """筛出可跑砍价助力的账号：配置里有 cut_bearer_token 才进。

    BASS 的 bearer_token 属于另一套 H5 登录态，且很快过期；只有显式配置了
    cut_bearer_token 的账号才启动子进程，避免整批必然 401 的失败。
    """
    out = []
    for c in confs:
        cfg = load_json(c, {}) or {}
        if isinstance(cfg, dict) and str(cfg.get("cut_bearer_token") or "").strip():
            out.append(c)
    return out


def select_fj_clock_confs(confs) -> list:
    """筛出可跑天天打卡的账号：有打卡专用 Bearer 或砍价 Bearer 才进。

    两者是同一套 BASS H5 票，所以只配了 cut_bearer_token 的老配置也能直接跑；
    都没有就没必要起一个必然「缺少 Bearer token」的子进程。
    """
    out = []
    for c in confs:
        cfg = load_json(c, {}) or {}
        if not isinstance(cfg, dict):
            continue
        if str(cfg.get("fj_clock_bearer_token") or cfg.get("cut_bearer_token") or "").strip():
            out.append(c)
    return out


# RotatingLog / Tee 已抽到 common.py（这里保留导入名以兼容已有调用与测试）


# ---------------------------------------------------------------- 辅助

def label_of(path: Path, field: str) -> str:
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        v = str(cfg.get(field) or "")
        if len(v) >= 4:
            return f"...{v[-4:]}"
    except Exception:
        # 读配置失败是预期降级：直接用文件名当显示名，不吞掉后续逻辑
        return path.stem
    return path.stem


def brief_error(text: str) -> str:
    """从子进程 stderr 里提炼一行人话，丢掉 traceback 噪音。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
        if "[ERROR]" in ln:
            return ln.split("] ", 1)[-1] if "] " in ln else ln
    for ln in reversed(lines):
        if "Error:" in ln or "失败" in ln or "过期" in ln:
            return ln
    return lines[-1] if lines else ""


def run_script(script: Path, conf: Path, args: list, timeout: int,
               name: str = "", idx: int = 0, total: int = 0, *,
               config_args=None) -> tuple:
    """跑一个子脚本。返回 (名称, 是否成功, 耗时, 输出文本)。

    输出不在子线程里直接打印，而是回传给主线程按顺序打印，
    否则并发执行时各账号的日志会交错在一起。
    签到 / 消消乐 / 秒杀三条链路共用这一份实现。
    """
    if config_args is None:
        config_args = ["--config", str(conf)]
    cmd = child_cmd(script, *config_args, *args)
    name = name or label_of(conf, "phone")
    head = f"--- [{idx}/{total}] {name}  ({conf.name}) ---" if idx else ""
    credential_key = _credential_key(script, conf)
    if known_dead(conf) and script.name not in ("cmcc_qqt.py", "cmcc_coc.py", "cmcc_cut.py", "cmcc_fj_clock.py"):
        # 全球通 access_token / COC User-Token 与 qwhd 的 app_token 互相独立：
        # qwhd 票据今天被判失效，不代表这两套凭证也不能用，故不走跳过分支。
        note_token_dead(name)
        with _TOKEN_DEAD_LOCK:
            _CREDENTIAL_SKIPS[str(conf.resolve())] = name
        text = f"{name}：凭证已过期，今天不再重试（重新导入抓包后自动恢复）"
        return name, False, 0.0, (head + "\n" + text) if head else text
    mtime0 = _conf_mtime(conf)
    buf = []
    t0 = time.time()
    ok = False
    try:
        # 子进程默认按系统代码页输出（Windows CI 上是 GBK），用 utf-8 解码会把
        # 「token 失效（401）」这类中文全 ignore 掉，导致凭证过期判定失效。
        # 强制子进程的 stdout/stderr 用 UTF-8，和脚本里的 setup_utf8() 一致。
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        with _RUN_SCRIPT_SLOTS:
            res = subprocess.run(cmd, capture_output=True, text=True, env=env,
                                 encoding="utf-8", errors="replace", timeout=timeout)
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        ok = res.returncode == 0
        # 只有明确的凭证失效信号才算（见 credential_dead），不看退出码：
        # 有的脚本打印完照样返回 0，只按退出码判会漏。
        # 注意这里不能用宽泛的 is_token_dead —— 「未登录」「过期」等业务提示
        # 会把整个号误标成死号，导致当天所有任务跳过。
        dead = credential_dead(out) or credential_dead(err)
        # 豆米只认 app_token（几小时寿命），签到靠 jwt 续期照常可用；豆米的
        # 「app_token 失效」不能把整个号标成死号，也不能清掉别的脚本留下的标记。
        # 全球通/COC 同理：access_token / User-Token 是另一套短寿命凭证，
        # 失效不该连坐 qwhd。
        if dead:
            if script.name in ("cmcc_doumi.py", "cmcc_qqt.py", "cmcc_coc.py", "cmcc_cut.py", "cmcc_fj_clock.py"):
                with _TOKEN_DEAD_LOCK:
                    _CREDENTIAL_OBSERVATIONS[credential_key] = name
            else:
                note_token_dead(name, credential_key)
        elif "--dry-run" not in args and _credential_recovered(script, out + "\n" + err):
            with _TOKEN_DEAD_LOCK:
                _CREDENTIAL_OBSERVATIONS[credential_key] = None
        if script.name not in ("cmcc_doumi.py", "cmcc_qqt.py", "cmcc_cut.py", "cmcc_fj_clock.py"):
            _set_dead(conf, mtime0, dead)
        if head:
            buf.append(head)
        weekly_limit = "本周已领，达到每周限领一次"
        if ok and script.name == "cmcc_sign.py":
            stdout_lines = set(out.splitlines())
            buf.extend(line for line in dict.fromkeys(err.splitlines())
                       if line not in stdout_lines and weekly_limit not in line)
        if out:
            tail = out[-1500:]
            for line in out.splitlines():
                if "追剧领福利" in line and "抽奖" in line and line not in tail:
                    buf.append(line)
            # @@RESULT 是 parse_result 取数的唯一来源。JSON 行可能比 tail 还长，
            # 或被 tail 从中间截断，那样整批结果就丢了——完整行必须补回来。
            result_line = None
            for line in out.splitlines():
                if line.strip().startswith(RESULT_MARK):
                    result_line = line
            buf.append(tail)
            # 放在 tail 之后，parse_result 反向取最后一条时才不会被 tail 里的旧结果抢先。
            if result_line is not None and result_line not in tail:
                buf.append(result_line)
        if weekly_limit in err:
            buf.append(f"  {weekly_limit}")
        if not ok:
            msg = brief_error(err) or brief_error(out)
            if msg:
                buf.append(f"  ↑ 失败原因：{msg}")
        if not out and not err:
            buf.append("(无输出)")
    except subprocess.TimeoutExpired:
        if head:
            buf.append(head)
        buf.append("超时，跳过")
    except Exception as e:
        if head:
            buf.append(head)
        buf.append(f"异常：{e}")
    return name, ok, round(time.time() - t0, 1), "\n".join(buf)


def run_one(platform_key: str, conf: Path, dry_run: bool, extra: list,
            idx: int = 1, total: int = 1) -> tuple:
    """跑一个平台账号。extra 由调用方按平台决定，两个平台都要透传。"""
    p = PLATFORMS[platform_key]
    args = (["--dry-run"] if dry_run else []) + list(extra or [])
    return run_script(p["script"], conf, args, 300,
                      label_of(conf, p["id_field"]), idx, total)


def _apply_sign_stats(conf: Path, text: str):
    """把一个账号的 @@RESULT 写回 stats.json（今日签到状态就在里面）。

    dashboard 只在「单号按钮」那几条路径上挂了 parser；run_all 是独立子进程
    （计划任务、一键签到、各个 bat 都走它），以前整批跑完不写库。结果晨间任务
    明明签到成功，总览卡片仍停在上一次单号操作的时间，还显示「今日未签」。
    """
    payload = parse_result(text)
    if not payload:
        return
    plat = payload.get("plat")
    if plat not in ("qwhd", "bass"):
        return
    try:
        import stats_store

        if plat == "qwhd":
            stats_store._apply_qwhd_result(stats_key("qwhdhub", conf.stem), payload)
        else:
            stats_store._apply_bass_result(stats_key("BASS", conf.stem), payload)
    except Exception as e:
        # 统计写不进去不能把这一轮签到拖垮，但也别静默——总览会一直停在旧状态
        print(f"  ! {conf.stem} 签到统计写入失败：{e}")


def run_platform(key: str, confs: list, dry_run: bool, extra: list,
                 delay: int = 0, *, feed_policy=None, feed_args=()) -> list:
    """跑一个平台下的所有账号。

    账号之间互不依赖（各自独立 token 与会话），所以默认并发执行；
    传了 --delay 时退回串行并保留账号间隔（错开请求更像真人操作）。
    """
    from features import blocked
    if blocked(key):
        return []
    results = []
    total = len(confs)

    def run_account(conf, idx):
        if not feed_args or not feed_due(feed_policy, conf.stem):
            return run_one(key, conf, dry_run, extra, idx, total)
        if dry_run:
            return run_one(key, conf, True, extra + list(feed_args), idx, total)

        # 同一账号的两轮计划任务重叠时，等前一轮写完再检查是否还要喂。
        with file_lock(_gui_path(f"feed_state.{conf.stem}"), timeout=310):
            if not feed_due(feed_policy, conf.stem):
                return run_one(key, conf, False, extra, idx, total)
            result = run_one(key, conf, False, extra + list(feed_args), idx, total)
            payload = parse_result(result[3]) or {}
            feeds = payload.get("feeds")
            if isinstance(feeds, int) and feeds > 0:
                mark_fed(conf.stem)
            return result

    if delay:
        for i, conf in enumerate(confs, 1):
            name, ok, sec, text = run_account(conf, i)
            _apply_sign_stats(conf, text)
            print(text)
            results.append((key, name, ok, sec))
            if i < total:
                w = random.randint(0, delay)
                print(f"  等待 {w} 秒 ...")
                time.sleep(w)
        return results

    workers = min(MAX_WORKERS, total)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        # 提交顺序固定，取结果也按顺序，输出不会交错
        futs = [ex.submit(run_account, c, i)
                for i, c in enumerate(confs, 1)]
        for fut, conf in zip(futs, confs):
            name, ok, sec, text = fut.result()
            _apply_sign_stats(conf, text)
            print(text)
            results.append((key, name, ok, sec))
    return results


def run_xxl(dry_run: bool, times: int, auto_times: bool = False) -> list:
    """跑消消乐：每个 configs_fj 配置一局。

    关卡每次现读 indexInfo.gameLevel（写死关卡会让次数扣了、关卡不动）；
    策略里打开 tasks 时，先做金币任务并把金币换成体力再玩。
    """
    if _offline("xxl"):
        return []
    script = script_path("cmcc_xiaoxiaole.py")
    d = BASE / "configs_fj"
    results = []
    if not script.exists():
        print("缺少 cmcc_xiaoxiaole.py，跳过消消乐")
        return results
    confs = account_configs(d) if d.exists() else []
    if not confs:
        print("configs_fj 下没有配置，跳过消消乐")
        return results

    print("\n" + "=" * 66)
    print(f" 消消乐   {len(confs)} 个账号")
    print("=" * 66)

    pol = (load_policy().get("xxl") or {})
    gap = int(pol.get("gap") or 15)
    star = int(pol.get("star") or 3)

    def one(idx, conf):
        args = ["--star", str(star), "--times", str(times), "--gap", str(gap)]
        if auto_times:
            # 新号把金币换成体力后，当日可玩次数会超过 --times 的 5 局；
            # 自动模式玩到体力/当日上限为止，不再把换来的体力留到过期。
            args.append("--auto-times")
        if not dry_run and pol.get("tasks"):
            args.append("--tasks")
            if idx > 0:
                # 多号并发时只让第一个子进程做全局互助力，避免重复发互点请求与状态锁竞争
                args.append("--skip-mutual")
        if dry_run:
            args.append("--dry-run")
        return run_script(script, conf, args, 900)

    played_accounts = []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(confs))) as ex:
        futs = [ex.submit(one, i, c) for i, c in enumerate(confs)]
        for fut in futs:
            name, ok, sec, text = fut.result()
            if text:
                print(text)
            results.append(("xxl", name, ok, sec))
            if re.search(r"^@@XXL_PLAYED [1-9][0-9]*$", text, re.MULTILINE):
                played_accounts.append(name)
    # 成功跑过的号写入当天状态：每小时那轮寻宝要靠它判断能否上报「参与消消乐」任务
    if not dry_run:
        mark_xxl_ran(played_accounts)
    return results


# ---------------------------------------------------------------- 主流程

def seckill_timeout(at: str = "") -> int:
    """秒杀子进程的超时上限（秒）。

    脚本内部要睡到开抢时刻（计划任务 11:55 启动、12:00 出手），
    超时必须覆盖等待、会话重试和开抢后的库存核对。
    所以按 --at 距现在还有多久来算，再留 15 分钟给抢购与重试。
    """
    if not at:
        return 6 * 3600
    try:
        hh, mm, *ss = at.split(":")
        now = datetime.datetime.now()
        target = now.replace(hour=int(hh), minute=int(mm),
                             second=int(ss[0]) if ss else 0, microsecond=0)
        wait = (target - now).total_seconds()
    except Exception:
        return 6 * 3600
    return max(900, int(wait) + 900)


def run_seckill(dry_run: bool, at: str = "") -> list:
    """跑签到有礼「每周秒杀」：每个 configs 配置一个号，等到 12:00 自动抢。"""
    if _offline("seckill"):
        return []
    script = script_path("cmcc_seckill.py")
    d = BASE / "configs"
    results = []
    if not script.exists():
        print("缺少 cmcc_seckill.py，跳过秒杀")
        return results
    confs = account_configs(d) if d.exists() else []
    if not confs:
        print("configs 下没有配置，跳过秒杀")
        return results

    print("\n" + "=" * 66)
    print(f" 秒杀抢券   {len(confs)} 个账号")
    print("=" * 66)

    timeout = seckill_timeout(at)

    def one(conf):
        args = ["--dry-run"] if dry_run else (["--at", at] if at else [])
        return run_script(script, conf, args, timeout)

    # 各号会话独立，必须并发等到同一开抢时刻；串行会让第二个号晚几十秒出手，
    # 而库存通常只有 1 份，晚到就等于抢不到。
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(confs))) as ex:
        futs = [ex.submit(one, c) for c in confs]
        for fut in futs:
            name, ok, sec, text = fut.result()
            if text:
                print(text)
            results.append(("seckill", name, ok, sec))
    return results


def run_voucher(dry_run: bool) -> list:
    """领券中心：按券的开放时间领未领过的免费券。"""
    if _offline("voucher"):
        return []
    script = script_path("cmcc_voucher.py")
    confs = account_configs(BASE / "configs")
    results = []
    if not script.exists() or not confs:
        print("缺少 cmcc_voucher.py 或 configs 下没有配置，跳过领券中心")
        return results
    print("\n" + "=" * 66)
    print(f" 领券中心   {len(confs)} 个账号")
    print("=" * 66)

    def one(conf):
        return run_script(script, conf, [] if dry_run else ["--go"], 900)

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(confs))) as ex:
        futs = [ex.submit(one, c) for c in confs]
        for fut in futs:
            name, ok, sec, text = fut.result()
            if text:
                print(text)
            results.append(("voucher", name, ok, sec))
    return results


def run_wed(dry_run: bool) -> list:
    """周三充值日：查询/完成拼图任务、抽奖并领取已集齐奖励。"""
    if _offline("wed"):
        return []
    from features import blocked
    if blocked("wed"):
        return []
    script = script_path("cmcc_wed.py")
    confs = account_configs(BASE / "configs")
    results = []
    if not script.exists() or not confs:
        print("缺少 cmcc_wed.py 或 configs 下没有配置，跳过周三充值日")
        return results
    print("\n" + "=" * 66)
    print(f" 周三充值日   {len(confs)} 个账号")
    print("=" * 66)

    def one(conf):
        return run_script(script, conf, ["--dry-run"] if dry_run else [], 900)

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(confs))) as ex:
        futs = [ex.submit(one, c) for c in confs]
        for fut in futs:
            name, ok, sec, text = fut.result()
            if text:
                print(text)
            results.append(("wed", name, ok, sec))
    return results


def run_xunbao(dry_run: bool, tasks: bool = False,
               mutual: bool = False, *, luck_accounts=()) -> list:
    """环闽寻宝记：投掉现有骰子、开宝箱，中奖写进到账台账。

    消消乐查该账号的当天状态，转盘查该账号在本轮的成功记录。
    """
    if _offline("xunbao"):
        return []
    confs = account_configs(PLATFORMS["bass"]["dir"])
    if not confs:
        print("环闽寻宝：没有福建账号，跳过。")
        return []
    script = script_path("cmcc_xunbao.py")
    if not script.is_file():
        print("环闽寻宝：缺少 cmcc_xunbao.py。")
        return [("xunbao", "环闽寻宝", False, 0)]

    # 活动期结束后所有接口都回 7013，白跑一轮还刷失败；下一期上线后自动恢复
    try:
        import cmcc_xunbao as XB
        ended, why = XB.activity_ended()
    except Exception:
        ended, why = False, ""
    if ended:
        print(f"环闽寻宝记：{why}，跳过（新一期开启后自动恢复）。")
        return []

    print(f"\n环闽寻宝记 · {len(confs)} 个福建账号")
    if mutual:
        # 先跑多号互助力，让本轮投骰能用上新获得的骰子
        try:
            import cmcc_xunbao as XB
            assist = XB.mutual_assist(dry_run=dry_run)
            for tag in assist["expired"]:
                conf = PLATFORMS["bass"]["dir"] / f"{tag}.json"
                note_token_dead(label_of(conf, "phone"), _credential_key(script, conf))
        except Exception as e:
            print(f"  [xunbao] 互助力异常：{e}")
    results = []
    for index, conf in enumerate(confs, 1):
        args = []
        if tasks:
            args.append("--tasks")
            name = label_of(conf, "phone")
            if xxl_ran_today(name):
                args.append("--did-xxl")
            if _account_recorded(name, luck_accounts):
                args.append("--did-luck")
        if dry_run:
            args.append("--dry-run")
        # 寻宝是顺手多拿一次，挂了不能把整轮签到判成失败
        try:
            name, ok, sec, text = run_script(
                script, conf, args, 600, idx=index, total=len(confs),
                config_args=["--key", conf.stem],
            )
        except Exception as e:
            print(f"  [xunbao] {conf.stem} 异常：{e}")
            results.append(("xunbao", conf.stem, False, 0.0))
            continue
        print(text)
        results.append(("xunbao", name, ok, sec))
    return results


def run_luck(dry_run: bool, tasks: bool = True) -> list:
    """用福建账号抽奖。

    tasks=True 时先刷「加抽奖次数」的任务（4 个任务实测能换 2 次），
    再把次数抽完；False 就是老行为，只花已有次数。
    """
    if _offline("luck"):
        return []
    confs = account_configs(PLATFORMS["bass"]["dir"])
    if not confs:
        print("优惠专区抽奖：没有福建账号，跳过。")
        return []
    script = script_path("cmcc_luck.py")
    if not script.is_file():
        print("优惠专区抽奖：缺少 cmcc_luck.py。")
        return [("luck", "优惠专区", False, 0)]

    print(f"\n优惠专区抽奖 · {len(confs)} 个福建账号")
    args = [] if tasks else ["--no-tasks"]
    if dry_run:
        args.append("--dry-run")
    results = []
    for index, conf in enumerate(confs, 1):
        # 转盘是「顺手多拿一次」，它挂掉不能把整轮签到判成失败
        try:
            name, ok, sec, text = run_script(
                script, conf, args, 600, idx=index, total=len(confs),
                config_args=["--key", conf.stem],
            )
        except Exception as e:
            print(f"  [luck] {conf.stem} 异常：{e}")
            results.append(("luck", conf.stem, False, 0.0))
            continue
        print(text)
        results.append(("luck", name, ok, sec))
    return results


def run_bill26_match(dry_run: bool) -> list:
    """2026 年度通信人设：configs/ 下多号互填暗号（一次子进程处理全部账号）。"""
    script = script_path("cmcc_bill26_match.py")
    if not script.is_file():
        print("缺少 cmcc_bill26_match.py，跳过年度人设互填")
        return []
    args = ["--dry-run"] if dry_run else []
    cmd = child_cmd(script, *args)
    t0 = time.time()
    ok = False
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180)
        out = (res.stdout or "").strip()
        err = (res.stderr or "").strip()
        if out:
            print(out)
        if err and res.returncode != 0:
            print(err)
        ok = res.returncode == 0
    except subprocess.TimeoutExpired:
        print("年度人设互填超时，跳过")
    except Exception as e:  # noqa: BLE001
        print(f"年度人设互填异常：{e}")
    return [("bill26_match", "年度人设互填", ok, round(time.time() - t0, 1))]


class _ThreadLocalStdout:
    """并行任务期间按线程收拢 print，任务结束后再由主线程整块输出。"""

    def __init__(self, base):
        self._base = base
        self._local = threading.local()

    def bind(self, buf):
        self._local.buf = buf

    def unbind(self):
        self._local.buf = None

    def _target(self):
        return getattr(self._local, "buf", None) or self._base

    def write(self, text):
        return self._target().write(text)

    def flush(self):
        flush = getattr(self._target(), "flush", None)
        if flush:
            flush()

    def isatty(self):
        return False

    def fileno(self):
        return self._base.fileno()

    def __getattr__(self, name):
        return getattr(self._base, name)


def _run_jobs(jobs, deps=None, *, results=None, max_workers=MAX_PARALLEL_JOBS):
    """并发跑互不依赖的顶层任务，返回 {任务名: 结果列表}。

    jobs: [(任务名, 无参函数)]；deps: {任务名: 必须先完成的任务名集合}。
    每个任务的 stdout 先收进自己的缓冲区，完成后由主线程整块打印，
    避免多个平台/活动的日志交错。
    """
    if results is None:
        results = {}
    if not jobs:
        return results
    deps = {name: set(ds) for name, ds in (deps or {}).items()}
    pending = dict(jobs)
    done_names = set()
    base_stdout = sys.stdout
    proxy = _ThreadLocalStdout(base_stdout)

    def worker(fn):
        buf = io.StringIO()
        proxy.bind(buf)
        try:
            return fn(), buf.getvalue()
        finally:
            proxy.unbind()

    sys.stdout = proxy
    try:
        workers = max(1, min(int(max_workers or 1), len(jobs)))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {}
            while pending or futures:
                for name in [n for n in pending if deps.get(n, set()) <= done_names]:
                    fn = pending.pop(name)
                    futures[ex.submit(worker, fn)] = name
                if not futures:
                    # 依赖指向了未提交的任务或出现环：兜底直接跑，不能卡死
                    for name, fn in list(pending.items()):
                        pending.pop(name)
                        futures[ex.submit(worker, fn)] = name
                    if not futures:
                        break
                finished, _ = wait(list(futures), return_when=FIRST_COMPLETED)
                for fut in finished:
                    name = futures.pop(fut)
                    try:
                        value, text = fut.result()
                    except Exception as e:  # noqa: BLE001  单个任务异常不拖垮其它任务
                        print(f"[{name}] 任务异常：{e}")
                        value, text = [], ""
                    if text:
                        sys.stdout.write(text)
                    results[name] = value or []
                    done_names.add(name)
    finally:
        sys.stdout = base_stdout
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--platform", choices=["qwhd", "bass", "doumi", "qqt", "coc", "coclucky",
                                          "cut", "fjclock", "zhangzhou", "all", "none"],
                    default="all")
    ap.add_argument("--doumi", action="store_true",
                    help="顺带跑移动爱购 AI豆苗养成记（与 qwhd 共用 configs/，默认不进 all）")
    ap.add_argument("--qqt", action="store_true",
                    help="顺带跑全球通签到/补签（configs/ 里配了 qqt_access_token 的账号）")
    ap.add_argument("--coc", action="store_true",
                    help="顺带跑 COC 7日打卡（configs/ 里配了 coc_user_token 的账号）")
    ap.add_argument("--coc-lucky3", action="store_true",
                    help="顺带跑 COC 幸运三日签（与 7日打卡共用 coc_user_token，不抽奖）")
    ap.add_argument("--cut", action="store_true",
                    help="顺带跑福建砍价助力（configs_fj/ 里配了 cut_bearer_token 的账号，默认只查状态）")
    ap.add_argument("--fj-clock", action="store_true",
                    help="顺带跑福建天天打卡（configs_fj/ 里配了 fj_clock/cut Bearer 的账号）")
    ap.add_argument("--delay", type=int, default=0)
    ap.add_argument("--extra", default="",
                    help='传给 BASS 脚本的额外参数，写成 --extra="--roll"')
    ap.add_argument("--xxl", action="store_true", help="签完之后接着跑消消乐")
    ap.add_argument("--xxl-times", type=int, default=5, help="消消乐每个号玩几局，默认 5")
    ap.add_argument("--xxl-auto-times", action="store_true",
                    help="消消乐玩到体力/当日次数用完，忽略 --xxl-times（策略 xxl.auto_times 也可开）")
    ap.add_argument("--luck", action="store_true",
                    help="优惠专区：先做加次数任务，再把转盘次数抽完")
    ap.add_argument("--xunbao", action="store_true", help="环闽寻宝记：投掉现有骰子")
    ap.add_argument("--xunbao-tasks", action="store_true",
                    help="寻宝顺手上报「参与天天大转盘」任务换骰子")
    ap.add_argument("--xunbao-mutual", action="store_true",
                    help="寻宝投骰前先多号互助力换骰子（同一号对每月一次）")
    ap.add_argument("--daily-only", action="store_true",
                    help="只补签到 + 领 BASS 每日奖励三档，用于每小时轮询")
    ap.add_argument("--log", default="", help="同时写一份按天轮转的日志")
    ap.add_argument("--no-notify", action="store_true", help="不推送失败告警")
    ap.add_argument("--keepalive", action="store_true",
                    help="只做 qwhdhub 会话保活（续期 jwt，不签到、不推送），用于定时任务")
    ap.add_argument("--app-keepalive", action="store_true",
                    help="只续期 App 原生会话（refreshSession，需配置 xk），不签到、不推送")
    ap.add_argument("--seckill", action="store_true",
                    help="签完之后接着跑签到秒杀（12:00 抢话费券）")
    ap.add_argument("--seckill-only", action="store_true",
                    help="只跑秒杀，不跑签到（用于秒杀专用计划任务）")
    ap.add_argument("--seckill-at", default="", help="秒杀开抢时刻，默认按 secConfig 自动选场次")
    ap.add_argument("--wed", action="store_true",
                    help="额外跑周三充值日拼图任务、抽奖与领券")
    ap.add_argument("--wed-only", action="store_true",
                    help="只跑周三充值日，不跑其它平台")
    ap.add_argument("--voucher", action="store_true",
                    help="额外跑领券中心（按开放时间领免费券）")
    ap.add_argument("--voucher-only", action="store_true",
                    help="只跑领券中心，不跑其它平台")
    ap.add_argument("--games", action="store_true",
                    help="顺带跑拓展活动：周六游戏中心 / 追剧领福利 / 玩游戏抽话费")
    ap.add_argument("--tasks", action="store_true",
                    help="顺带跑签到页 AI豆任务")
    ap.add_argument("--games-only", action="store_true",
                    help="只跑拓展活动三个，不跑其它平台")
    args = ap.parse_args()

    # 让子脚本别自己推「凭证过期」——本轮结束由这里合并成一条
    os.environ["CMCC_NOTIFY_BATCH"] = "1"
    with _TOKEN_DEAD_LOCK:
        TOKEN_DEAD_ACCOUNTS.clear()
        _CREDENTIAL_OBSERVATIONS.clear()
        _CREDENTIAL_SKIPS.clear()

    # 额外参数按平台分发：--extra 是给 BASS 的，qwhd 的由模式开关自己决定。
    # 早先两个平台共用一个 extra 字符串、却只透传给 bass，导致 --keepalive
    # 的 --login-only 被丢掉，保活任务变成了每 90 分钟真签到一次。
    extra_map = {"qwhd": [], "bass": args.extra.split() if args.extra else [],
                 "doumi": [], "qqt": [], "coc": [], "coclucky": ["--lucky3"],
                 "cut": [], "fjclock": [], "zhangzhou": []}
    feed_args = []
    # 策略读一次就够：bass 段落是喂养/任务这类子项，luck / xunbao 这些是顶层开关。
    # 早先全从 policy["bass"] 里取，顶层开关永远是 None → 一律走默认 True，
    # 结果「设置」里取消勾选不生效。
    policy = load_policy()
    luck_tasks = bool(policy.get("luck_tasks", True))

    # 只领每日奖励：只跑 BASS，且把 --daily-only 透传给 cmcc_fj.py
    if args.daily_only:
        args.platform = "bass"
        args.xxl = False
        extra_map["bass"].append("--daily-only")
        # 自动策略（控制台「自动策略」面板保存一次即可）：这一轮顺带喂养、阶段满了怎么办、
        # 领哪一档奖品。不读策略就等于回到「只领三档、不喂」的老行为。
        pol = (policy.get("bass") or {})
        feed = int(pol.get("feed") or 0)
        feed_all = bool(pol.get("feed_all"))
        if feed > 0 or feed_all:
            # 喂到用完时轮数由脚本按当前饲料算，这里不传数字
            feed_args = ["--feed-all"] if feed_all else ["--feed", str(feed)]
        full = str(pol.get("on_stage_full") or "stop")
        if full == "claim":
            extra_map["bass"].append("--auto-claim")
        elif full == "continue":
            extra_map["bass"].append("--continue-stage")
        prize = str(pol.get("prize") or "fee")
        if prize in ("fee", "flow", "discount"):
            extra_map["bass"] += ["--prize", prize]
        if pol.get("tasks"):
            extra_map["bass"].append("--tasks")
        # 天天大转盘的免费次数当天不用就清零，跟着每日奖励一起抽完。
        # 加次数任务（4 个）由 luck_tasks 控制，默认顺手做掉——实测能从 0 换到 2 次。
        args.luck = args.luck or bool(policy.get("luck", True))
        # 券来世界（App 首页访问活动）：每天一次 500 饲料，先打开页面再上报
        if policy.get("coupon_world", True):
            extra_map["bass"].append("--coupon-world")
        # 寻宝的骰子当天不用就作废，跟着每日奖励一起投掉
        args.xunbao = args.xunbao or bool(policy.get("xunbao", True))
        args.xunbao_tasks = args.xunbao_tasks or bool(policy.get("xunbao_tasks", True))
        args.xunbao_mutual = args.xunbao_mutual or bool(policy.get("xunbao_mutual", True))
        if pol.get("fb_tasks"):
            extra_map["bass"].append("--fb-tasks")

    # 只跑秒杀：不签到（资格由秒杀脚本自己补签），也不跑别的平台
    if args.seckill_only:
        args.seckill = True
        args.xxl = False
        args.platform = "none"

    # 只跑周三充值日：拼图抽奖与领券独立于普通签到和每日秒杀
    if args.wed_only:
        args.wed = True
        args.xxl = False
        args.seckill = False
        args.platform = "none"

    # 只跑领券中心：与签到/秒杀/周三活动独立，凭证来自 HAR 导入的 voucher_uid
    if args.voucher_only:
        args.voucher = True
        args.xxl = False
        args.seckill = False
        args.wed = False
        args.games = False
        args.platform = "none"

    # 保活 / 只读检查：不签到或只读探测，都不推送手机通知
    if args.keepalive:
        args.platform = "qwhd"
        args.xxl = False
        args.dry_run = False
        args.no_notify = True
        extra_map["qwhd"].append("--login-only")
    if args.dry_run:
        args.no_notify = True

    # 拓展活动（周六游戏中心 / 追剧 / 玩游戏抽话费）需要透传 --games，
    # 否则这些代码写好了却永远没人调用。
    if args.games:
        extra_map["qwhd"].append("--games")
    if args.tasks:
        extra_map["qwhd"].append("--tasks")
    # 连签/累计签到奖励（如「5签5GB流量券」）是已经挣到的，签完就领；
    # 早先计划任务从不传 --claim，奖励一直躺着没人领。保活只登录，不领。
    if (not args.keepalive and policy.get("sign_claim", True)
            and "--claim" not in extra_map["qwhd"]):
        extra_map["qwhd"].append("--claim")

    # 只跑拓展活动：qwhdhub 侧三个活动，不碰 BASS / 消消乐 / 秒杀
    if args.games_only:
        args.platform = "qwhd"
        args.xxl = False
        args.seckill = False
        args.wed = False
        if "--games" not in extra_map["qwhd"]:
            extra_map["qwhd"].append("--games")

    log = RotatingLog(args.log)
    if log.enabled:
        sys.stdout = Tee(log)

    if args.app_keepalive:
        # App 原生票据续期：自产签名头 + 标准 AES body，不依赖 so cipher。
        # xk 是设备级凭证，可跨账号共用；每个账号的 app_token 仍需自身有效。
        # 该站要求 TLS legacy renegotiation，Python <3.12 没有对应开关，直接
        # 静默退出（退出码 0）：否则每 15 分钟的计划任务都会刷一轮 SSLError。
        if not hasattr(ssl, "OP_LEGACY_SERVER_CONNECT"):
            print("[app-keepalive] 当前 Python 缺少 ssl.OP_LEGACY_SERVER_CONNECT"
                  "（需 3.12+），跳过会话续期")
            return 0
        from cmcc_session import refresh_app_session
        args.platform = "none"
        args.no_notify = True
        ok = total = 0
        for conf in account_configs(BASE / "configs"):
            cfg = load_json(conf)
            if not cfg.get("xk") or not cfg.get("app_token"):
                continue
            total += 1
            res = refresh_app_session(cfg)
            stamp = time.strftime("%H:%M:%S")
            if res["ok"]:
                ok += 1
                # 措辞用「会话仍有效」：它是滑动续期（每次清零空闲计时），但成功本身只
                # 说明这一刻还没过期，不代表拿到了新票（见 docs/reverse 8.8 节）。
                print(f"[app-keepalive] {stamp} {conf.stem}: 会话仍有效")
            else:
                print(f"[app-keepalive] {stamp} {conf.stem}: {res['msg']}")
        # 没有可续期的账号（缺 xk / app_token）时 total=0，静默退出、不推送；
        # 会话失效或设备指纹缺失也只写日志。--no-notify 保证这条计划任务
        # 永远不会每 15 分钟推一次失败通知。
        print(f"[app-keepalive] {time.strftime('%H:%M:%S')} 完成 {ok}/{total} 个账号")
        return 0

    # 策略包：每几小时联网看一次有没有新的活动配置（签名不对、断网都继续用本地的）。
    # 子脚本只读本地已验签的那份，所以要在起子进程之前做。
    try:
        import strategy
        res = strategy.auto_refresh()
        if res:
            print(f"[策略包] {res['msg']}")
    except Exception as e:  # noqa: BLE001  策略包出错不能耽误签到
        print(f"[策略包] 检查失败，照旧用本地配置：{e}")

    # 地市活动跟着 all 一起跑：每个号按地区自己挑（select_region_confs），
    # 对不上的号不起子进程。
    keys = ["qwhd", "bass", "zhangzhou"] if args.platform == "all" else (
        [] if args.platform == "none" else [args.platform])
    # 豆苗默认不进 all：它和 qwhd 共用 configs/，每次签到都跑会重复请求。
    # 用 --doumi 显式带上，或 --platform doumi 单独跑。
    if args.doumi and "doumi" not in keys:
        keys.append("doumi")
    # 全球通同样不进 all：凭证独立、活动可选，且没配凭证的账号要直接跳过。
    if args.qqt and "qqt" not in keys:
        keys.append("qqt")
    # COC 7日打卡同样不进 all：User-Token 短寿命且需 App 内登录，默认跳过。
    if args.coc and "coc" not in keys:
        keys.append("coc")
    # 幸运三日签同样不进 all：与 7日打卡共用凭证，但活动可选，显式 --coc-lucky3 才跑。
    if args.coc_lucky3 and "coclucky" not in keys:
        keys.append("coclucky")
    # 砍价助力同样不进 all：Bearer 短寿命、且默认只查状态，必须显式 --cut。
    if args.cut and "cut" not in keys:
        keys.append("cut")
    # 天天打卡同理：和砍价共用一张短寿命 Bearer，只有显式 --fj-clock 才跑。
    if args.fj_clock and "fjclock" not in keys:
        keys.append("fjclock")
    jobs = []
    deps = {}
    results_by_job = {}

    def add_job(name, fn):
        jobs.append((name, fn))

    for key in keys:
        from features import blocked
        if blocked(key):
            continue
        p = PLATFORMS[key]
        why = region.offline(key)     # 已结束 / 没开始 / 策略包停用
        if why:
            print(f"[{p['name']}] {why}，跳过")
            continue
        d = p["dir"]
        if not d.exists():
            print(f"[{p['name']}] 目录不存在：{d}")
            continue
        confs = account_configs(d)
        if key == "qqt":
            # 全球通是可选接入：只跑显式标记 global 且配了 qqt_access_token 的账号，
            # 否则每个号都会起一个必然跳过的子进程。普通账号一律排除。
            confs = select_qqt_confs(confs)
            if not confs:
                print(f"[{p['name']}] 没有可跑的全球通账号（需账号类型=全球通且已配置 qqt_access_token），跳过")
                continue
        if key in ("coc", "coclucky"):
            confs = select_coc_confs(confs)
            if not confs:
                print(f"[{p['name']}] 没有可跑的 COC 账号（需配置 coc_user_token），跳过")
                continue
        if key == "cut":
            confs = select_cut_confs(confs)
            if not confs:
                print(f"[{p['name']}] 没有可跑的砍价账号（需配置 cut_bearer_token），跳过")
                continue
        if key == "fjclock":
            confs = select_fj_clock_confs(confs)
            if not confs:
                print(f"[{p['name']}] 没有可跑的打卡账号（需配置 fj_clock_bearer_token 或 cut_bearer_token），跳过")
                continue
        if not confs:
            print(f"[{p['name']}] 没有配置文件（{d.name}/）")
            continue
        confs, skipped = select_region_confs(key, confs)
        for line in skipped:
            print(f"[{p['name']}] {line}")
        if not confs:
            print(f"[{p['name']}] 没有地区对得上的账号（活动限{region.scope_label(key)}），跳过")
            continue

        scheduled_feed = {"feed_policy": pol, "feed_args": feed_args} if feed_args else {}

        def run_platform_job(key=key, p=p, confs=confs,
                             scheduled_feed=scheduled_feed):
            print("\n" + "=" * 66)
            print(f" {p['name']}   {len(confs)} 个账号")
            print("=" * 66)
            return run_platform(key, confs, args.dry_run,
                                extra_map[key], args.delay, **scheduled_feed)

        add_job(f"platform:{key}", run_platform_job)

    if args.luck:
        add_job("luck", lambda: run_luck(args.dry_run, tasks=luck_tasks))

    if args.xxl:
        xxl_pol = policy.get("xxl") or {}
        add_job("xxl", lambda: run_xxl(
            args.dry_run, args.xxl_times,
            args.xxl_auto_times or bool(xxl_pol.get("auto_times", False))))

    # 寻宝要等转盘 / 消消乐跑完：它的加骰子任务里有「参与天天大转盘」
    # 「参与一起消消乐」，只有这两件事**真做过**才允许上报换骰子，失败时宁可少拿也不空报。
    # 注意两个计划任务是分开的：11:45 只跑消消乐，每小时只跑寻宝（xxl=False），
    # 所以消消乐的「做过」不能只看本轮 results，还要读当天状态文件（mark_xxl_ran 写的）。
    # 其余平台/活动互不依赖，由 _run_jobs 并发执行。
    if args.xunbao:
        deps["xunbao"] = {name for name in ("luck", "xxl")
                          if any(job_name == name for job_name, _ in jobs)}

        def run_xunbao_job():
            luck_accounts = [name for key, name, ok, _sec
                             in results_by_job.get("luck", [])
                             if key == "luck" and ok]
            return run_xunbao(args.dry_run, tasks=args.xunbao_tasks,
                              mutual=args.xunbao_mutual, luck_accounts=luck_accounts)

        add_job("xunbao", run_xunbao_job)

    if args.seckill:
        add_job("seckill", lambda: run_seckill(args.dry_run, args.seckill_at))

    if args.wed:
        add_job("wed", lambda: run_wed(args.dry_run))

    if args.voucher:
        add_job("voucher", lambda: run_voucher(args.dry_run))

    # 年度人设多号互填暗号：--games 时 configs/ 有两个以上账号才跑；
    # 排在 qwhd 前面，让互填得到的抽奖券在同一轮 bill26 抽奖里用上。
    if ((args.games or args.games_only)
            and any(job_name == "platform:qwhd" for job_name, _ in jobs)):
        qdir = PLATFORMS["qwhd"]["dir"]
        if len(account_configs(qdir)) >= 2:
            add_job("bill26_match", lambda: run_bill26_match(args.dry_run))
            deps["platform:qwhd"] = {"bill26_match"}

    # --delay 的语义是错峰少并发：保持原来的串行节奏，其它情况并发跑。
    _run_jobs(jobs, deps, results=results_by_job,
              max_workers=1 if args.delay else MAX_PARALLEL_JOBS)
    results = []
    for name, _fn in jobs:
        results.extend(results_by_job.get(name) or [])

    if not results:
        print("\n没有任何账号被执行。")
        # 显式只跑全球通/COC/砍价/打卡、但还没有符合条件的账号时，这是正常跳过而不是失败
        return 0 if keys in (["qqt"], ["coc"], ["coclucky"], ["cut"], ["fjclock"], ["zhangzhou"]) else 1

    print("\n" + "=" * 66)
    print(" 汇总")
    print("=" * 66)
    for key, name, ok, sec in results:
        print(f"  {'✓' if ok else '✗'} [{key:<4}] {name:<10} {sec:>6.1f}s")
    good = sum(1 for _, _, ok, _ in results if ok)
    print(f"\n  {good}/{len(results)} 成功")

    # 给邮箱监听用的触发标记：只有「票失效了、今天还没全做完」才值得去收 HAR
    if TOKEN_DEAD_ACCOUNTS:
        mark_mail_needed(TOKEN_DEAD_ACCOUNTS)
    elif not args.dry_run and should_mark_done(args.platform, good, len(results)):
        mark_today_done()

    # 推送通道配置：战报和失败提醒都用它
    cfgs = []
    for key in keys:
        for f in account_configs(PLATFORMS[key]["dir"]):
            cfgs.append(load_json(f, {}))
    ch = collect_notify_settings(*cfgs)

    # 今天是否真的干完活了：本轮成功 / 当天到账 / 当天有非只读的成功执行。
    # 本轮 results 直接传进去——run_all 自己不写 runs.json，不能等 dashboard 记。
    done = today_finished(results=results, dry_run=args.dry_run)

    # 做完就推「今日战报」：当天到手的东西按账号分组。
    # 不再要求「全部成功且无过期」——只要今天真有收获就发总结。
    # notify_once 按天去重，每小时轮询也只会推一条；只读检查（--dry-run 已置 no_notify）不推通知。
    if not args.no_notify and done:
        try:
            from common import daily_report
            title, detail = daily_report()
            notify_once("daily_report", title, detail, ch["bark_url"],
                        ch["serverchan_sendkey"], hours=20,
                        pushplus_token=ch["pushplus_token"])
        except Exception as e:
            print(f"  [战报] 生成失败：{e}")

    if not args.dry_run:
        expired = {key: name for key, name in _CREDENTIAL_OBSERVATIONS.items()
                   if name is not None}
        recovered = [key for key, name in _CREDENTIAL_OBSERVATIONS.items() if name is None]
        credential_channels = ch if not done and not args.no_notify else {}
        notify_credentials(expired, recovered, _CREDENTIAL_SKIPS,
                           token_dead_notice, credential_channels)

    # 失败才推送，避免每天正常签到都打扰；同类事当天只推一条
    if not args.no_notify and (good != len(results) or TOKEN_DEAD_ACCOUNTS):

        bad = [f"{k}:{n}" for k, n, ok, _ in results if not ok and n not in TOKEN_DEAD_ACCOUNTS]
        if bad:
            notify_once("run_failed", "中国移动签到失败",
                        f"{good}/{len(results)} 成功\n失败账号：{', '.join(bad)}",
                        ch["bark_url"], ch["serverchan_sendkey"], hours=20,
                        pushplus_token=ch["pushplus_token"])

    # 口径：跳过的过期号不算失败。只要失败项都是「凭证已过期/已跳过」的号，
    # 其余全成功就返回 0，避免 Windows 任务计划把每小时那轮一直显示成「失败」。
    # 仍有真失败（普通账号出错）才返回 1。
    real_bad = [r for r in results if not r[2] and r[1] not in TOKEN_DEAD_ACCOUNTS]
    return 1 if real_bad else 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--scheduler-cli":
        del sys.argv[1]
        from cmcc_platform.scheduler import _cli
        _cli()
    else:
        sys.exit(main())
