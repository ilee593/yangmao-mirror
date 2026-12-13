#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中国移动「周三充值日」签到打卡。

链路：hlwyxhdhub 活动会话 → querySignActInfo（签到态/任务列表）
→ signFinishTask({"taskId":"llym"}) 完成「浏览签到活动页面」即当日签到。
邀请助力、真实充值不代做；秒杀抽奖因 constId 由前端现场生成、来源未确认，暂不自动化。

用法：
  python cmcc_wed.py --config configs/1234.json --dry-run
  python cmcc_wed.py --config configs/1234.json
  python run_all.py --wed-only --dry-run

说明：queryActivityInfo 是进页登记，dry-run 不做任务、不抽奖、不领券，
但建立会话和进页登记仍可能被服务端记作「每日登录」。
"""
from __future__ import annotations

import argparse
import logging
import random
import sys
import time

import requests

from cmcc_extra import ActConfig
from cmcc_sign import BASE, Config, api_headers, exchange_session, notify
from common import record_award

log = logging.getLogger("cmcc_wed")

WED_ACT_URL = (
    "https://wx.10086.cn/hlwyxhdhub/act-wedrecharge/1024101716"
    "?pageId=1849008675699650560&channelId=P00000093619"
)
API_WED = BASE + "/hlwyxhdhub/api/wedrecharge"

TIER_NAMES = {"dp1": "95折话费券", "dp2": "9折话费券", "dp3": "8折话费券"}
PUZZLE_RECEIVE = {1: "r6", 2: "r5", 3: "r4"}
RECEIVE_LABELS = {"r6": "95折话费券", "r5": "9折话费券", "r4": "8折话费券"}

# 真实抓包证实：「浏览签到活动页面」(llym) 上报成功即当日签到，可自动化。
SIGN_TASK_ID = "llym"

# taskType=5 的任务是「参与周三充值日活动，手动参与打卡」（taskId 形如 ljdk2/4/6/7），
# 上报走的也是 signFinishTask。2026-12-03 16:02 抓包实证：isTodaySign=0 时上报
# ljdk2 → 回读 isTodaySign=1、signTimes 1→2。有的号 llym 早已 status=2（以前做过），
# 只报 llym 不会把今天签上，必须再补一个手动打卡任务。
CLOCK_TASK_TYPE = "5"

# 不伪造真实行为；涉及消费/拉人的任务不代做。
MANUAL_SKIP = {
    "yqyh": "需真实用户邀请助力",
    "czhf": "需真实充值，涉及消费，不自动化",
    "dlhd": "进页自动完成",
}


def rec_login(s: requests.Session, referer: str, lines: list[str]) -> None:
    """进活动页先走 _pub/rec_login，注册本号的 wedrecharge 插件会话。

    18:48 抓包实证：该 GET 会下发活动用的 JSESSIONID；不先调它，后面的
    finishTask / queryPictureActInfo 会回「FAILED 插件中不包含此路径」。
    """
    try:
        r = s.get(f"{API_WED}/_pub/rec_login", headers=api_headers(referer), timeout=30)
        r.raise_for_status()
        resp = r.json()
        if str(resp.get("code")) not in ("0", "SUCCESS"):
            lines.append(f"[会话] rec_login：{resp.get('code')} {resp.get('msg') or ''}".strip())
    except Exception as e:
        lines.append(f"[会话] rec_login 失败：{e}")


def wed_api(s: requests.Session, referer: str, path: str, payload: dict | None = None):
    """调用周三充值日接口；该 hub 的成功码是字符串 ``"0"``。"""
    r = s.post(f"{API_WED}/{path}", json=payload or {},
               headers=api_headers(referer), timeout=30)
    r.raise_for_status()
    resp = r.json()
    if str(resp.get("code")) != "0":
        raise RuntimeError(f"{path} 失败: {resp.get('code')} {resp.get('msg')}")
    data = resp.get("data")
    return data if data is not None else {}


def puzzle_complete(pieces: dict) -> bool:
    """当前拼图所有碎片都至少持有一份才算集齐。"""
    return bool(pieces) and all(
        str(v).isdigit() and int(v) >= 1 for v in pieces.values()
    )


def quota_left(task: dict) -> int | None:
    """月度剩余次数；没有配额字段时不由客户端设限。"""
    req = task.get("requireTimes")
    try:
        req = int(req)
    except (TypeError, ValueError):
        return None
    if req <= 0:
        return None
    try:
        done = int(task.get("completedTimes") or 0)
    except (TypeError, ValueError):
        done = 0
    return max(0, req - done)


def task_list_of(state: dict) -> list[dict]:
    """querySignActInfo 的 taskList 兼容 list / dict 两种包法。"""
    tasks = (state or {}).get("taskList") or []
    if isinstance(tasks, dict):
        tasks = tasks.get("taskList") or tasks.get("tasks") or []
    return [t for t in tasks if isinstance(t, dict)]


def pending_clock_tasks(tasks: list[dict]) -> list[dict]:
    """今天还没做的「手动参与打卡」任务，按 order 升序。

    status=2 表示服务端已记为完成；MANUAL_SKIP 里的（充值/邀请）一律不碰。
    只回传任务对象，真上报由调用方决定，且一次只报一个，避免把四个档位
    全刷一遍（服务端可能按天只认一次）。
    """
    out = [t for t in tasks
           if str(t.get("taskType")) == CLOCK_TASK_TYPE
           and str(t.get("taskId") or "")
           and str(t.get("taskId")) not in MANUAL_SKIP
           and str(t.get("status")) != "2"]
    return sorted(out, key=lambda t: (t.get("order") is None, t.get("order") or 0))


def clock_via_task(s: requests.Session, referer: str, task: dict,
                   lines: list[str]) -> bool:
    """上报一个手动打卡任务；成功返回 True（是否算签到由调用方回读判断）。"""
    tid = str(task.get("taskId") or "")
    add = task.get("addDrawTimes")
    try:
        wed_api(s, referer, "signFinishTask", {"taskId": tid})
    except Exception as e:
        lines.append(f"[签到] 打卡任务 {tid} 未完成：{e}")
        return False
    lines.append(f"[签到] 已上报手动打卡任务 {tid}" + (f"（+{add} 次）" if add else ""))
    return True


def task_lines(tasks: list[dict]) -> list[str]:
    lines = []
    for t in sorted(tasks, key=lambda x: x.get("order", 99)):
        tid = str(t.get("taskId") or "")
        title = t.get("title") or tid
        left = quota_left(t)
        add = t.get("addDrawTimes") or 1
        quota = (f"，月度 {t.get('completedTimes') or 0}/{t.get('requireTimes')}"
                 if left is not None else "")
        if t.get("status") == 2 or left == 0:
            lines.append(f"✓ {title}（+{add} 次{quota}，已完成或今日不可做）")
        elif tid in MANUAL_SKIP:
            lines.append(f"· {title}（+{add} 次{quota}，{MANUAL_SKIP[tid]}）")
        else:
            lines.append(f"→ {title}（+{add} 次{quota}，可自动上报）")
    return lines


def finish_tasks(s: requests.Session, referer: str,
                 tasks: list[dict], lines: list[str]) -> None:
    """完成可代做任务；真实充值、邀请和人工浏览任务绝不自动提交。"""
    # llym 与手动打卡任务由签到流程经 signFinishTask 处理，这里不能重复上报
    todo = [t for t in tasks
            if str(t.get("taskId") or "") not in MANUAL_SKIP
            and str(t.get("taskId") or "") != SIGN_TASK_ID
            and str(t.get("taskType")) != CLOCK_TASK_TYPE
            and t.get("status") != 2 and quota_left(t) != 0]
    for t in todo:
        tid = str(t.get("taskId") or "")
        title = t.get("title") or tid
        if not tid:
            continue
        try:
            # 18:48 抓包实证：任务上报走 signFinishTask（finishTask 是不存在的路径）
            data = wed_api(s, referer, "signFinishTask", {"taskId": tid})
            add = data.get("addDrawTimes") if isinstance(data, dict) else None
            lines.append(f"[任务] {title} 完成" + (f"，+{add} 次" if add else ""))
        except Exception as e:
            lines.append(f"[任务] {title} 未自动完成：{e}")
        time.sleep(random.uniform(0.8, 1.5))


def draw_all(s: requests.Session, referer: str, lines: list[str],
             max_draws: int = 30) -> None:
    """抽完当前可用次数；每抽前重查状态，集齐当前拼图就停手。"""
    total = 0
    for _ in range(max_draws):
        state = wed_api(s, referer, "queryPictureActInfo")
        try:
            times = int(state.get("drawTimes") or 0)
            active = int(state.get("activeIndex") or 1)
        except (TypeError, ValueError):
            lines.append("[抽奖] 停止：活动状态字段格式异常")
            break
        if times <= 0:
            break
        pieces = (state.get("pictureList") or {}).get(str(active)) or {}
        if puzzle_complete(pieces):
            lines.append(f"[抽奖] 拼图{active}已集齐，剩余 {times} 次保留")
            break
        r = s.post(f"{API_WED}/drawPicture", json={"round": f"dp{active}"},
                   headers=api_headers(referer), timeout=30)
        r.raise_for_status()
        resp = r.json()
        if str(resp.get("code")) != "0":
            lines.append(f"[抽奖] 停止：{resp.get('code')} {resp.get('msg')}")
            break
        total += 1
        prize = (resp.get("data") or {}).get("prize") or {}
        log.info("[抽奖] dp%s 第 %d 抽，碎片 %s", active, total,
                 prize.get("prizeId") or prize.get("prizeName") or "?")
        time.sleep(random.uniform(1, 2))
    lines.append(f"[抽奖] 本次共抽 {total} 次")


def receive_ready(s: requests.Session, referer: str,
                  state: dict, lines: list[str], account: str = "") -> None:
    """领取已集齐拼图；已领过按正常状态处理，不重复报错。"""
    pics = state.get("pictureList") or {}
    for idx_s in sorted(pics, key=lambda x: int(x) if str(x).isdigit() else 999):
        if not str(idx_s).isdigit() or not puzzle_complete(pics[idx_s] or {}):
            continue
        rnd = PUZZLE_RECEIVE.get(int(idx_s))
        if not rnd:
            continue
        label = RECEIVE_LABELS.get(rnd, rnd)
        r = s.post(f"{API_WED}/receiveNew", json={"round": rnd},
                   headers=api_headers(referer), timeout=30)
        r.raise_for_status()
        resp = r.json()
        msg = resp.get("msg") or ""
        if str(resp.get("code")) == "0":
            prizes = (resp.get("data") or {}).get("actPrizes") or []
            names = "、".join(filter(None, (p.get("prizeName") for p in prizes)))
            lines.append(f"[领取] {label} 领取成功" + (f"（{names}）" if names else ""))
            for p in prizes:
                name = str((p or {}).get("prizeName") or "").strip()
                if name:
                    record_award(account, "周三充值日", name, kind="discount")
        elif "已领取" in msg:
            lines.append(f"[领取] {label} 已领取过")
        else:
            lines.append(f"[领取] {label} 领取失败：{msg or resp.get('code')}")
        time.sleep(random.uniform(1, 2))


def is_signed(state: dict) -> bool:
    """抓包里 isTodaySign 是数字 0/1，兼容字符串形式。"""
    return str(state.get("isTodaySign")) in ("1", "True", "true")


def do_sign(s, referer: str, lines: list[str]) -> None:
    """上报「浏览签到活动页面」完成当日签到；偶发 160030 重试。"""
    for attempt in range(1, 4):
        try:
            wed_api(s, referer, "signFinishTask", {"taskId": SIGN_TASK_ID})
            lines.append(f"[签到] 打卡成功（第 {attempt} 次）")
            return
        except Exception as e:
            msg = str(e)
            if "160030" in msg and attempt < 3:
                lines.append(f"[签到] 网络异常，重试 {attempt}/3")
                time.sleep(random.uniform(1.0, 2.0))
                continue
            lines.append(f"[签到] 失败：{msg}")
            return


def run(cfg: Config, dry_run: bool, do_tasks: bool = True,
        do_draw: bool = True, do_claim: bool = True,
        max_draws: int = 30) -> list[str]:
    # ActConfig 只替换活动入口，账号凭证仍来自原配置。
    s, referer = exchange_session(ActConfig(cfg, WED_ACT_URL))
    lines: list[str] = []
    rec_login(s, referer, lines)                      # 注册活动插件会话
    wed_api(s, referer, "queryActivityInfo")          # 进页登记
    state = wed_api(s, referer, "querySignActInfo")   # 签到态 + 任务列表
    tasks = task_list_of(state)

    signed = is_signed(state)
    times = state.get("signTimes")
    last = state.get("lastSignDay")
    lines.append(f"签到状态：{'今日已签' if signed else '今日未签'}"
             + (f"（连签 {times} 天，上次 {last}）" if times else ""))
    lines += task_lines(tasks)

    if signed:
        lines.append("[签到] 今日已签，跳过")
    elif dry_run:
        lines.append("[签到] [dry-run] 未上报打卡")
    else:
        do_sign(s, referer, lines)
        final = wed_api(s, referer, "querySignActInfo")  # 回读确认
        if not is_signed(final):
            # llym 早做过（status=2）的号只报 llym 不会把今天签上，
            # 再补一个还没做的手动打卡任务，然后回读一次收工（最多 2 次写）。
            todo = pending_clock_tasks(task_list_of(final))
            if todo and clock_via_task(s, referer, todo[0], lines):
                final = wed_api(s, referer, "querySignActInfo")
            elif not todo:
                lines.append("[签到] 没有可上报的打卡任务（都已做过或被跳过）")
        lines.append(f"终态：{'今日已签' if is_signed(final) else '今日未签'}")
    if dry_run:
        lines.append("[dry-run] 未上报签到、未做任务、未抽奖、未领奖")
        return lines

    # 任务、抽奖、领奖此前只有函数没有调用点，这里按开关接上：
    # 真实充值 / 邀请类任务由 finish_tasks 内部过滤，dry-run 上面已提前返回。
    if do_tasks:
        try:
            finish_tasks(s, referer, tasks, lines)
        except Exception as e:
            lines.append(f"[任务] 未完成：{e}")
    if do_draw:
        try:
            draw_all(s, referer, lines, max_draws=max_draws)
        except Exception as e:
            # 有的号活动插件未启用，queryPictureActInfo 会回「插件中不包含此路径」；
            # 这不该把已经做完的任务结果整个吞掉。
            lines.append(f"[抽奖] 跳过：{e}")
    if do_claim:
        try:
            pic_state = wed_api(s, referer, "queryPictureActInfo")
            receive_ready(s, referer, pic_state, lines, account=str(cfg.phone or ""))
        except Exception as e:
            lines.append(f"[领取] 跳过：{e}")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description="中国移动「周三充值日」拼图抽奖与领券")
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--dry-run", action="store_true",
                    help="只查询；不做任务、不抽奖、不领券")
    ap.add_argument("--no-tasks", action="store_true", help="不做任务")
    ap.add_argument("--no-draw", action="store_true", help="不消耗抽奖次数")
    ap.add_argument("--no-claim", action="store_true", help="不领取已集齐奖励")
    ap.add_argument("--max-draws", type=int, default=30, help="单次最多抽奖次数")
    args = ap.parse_args()
    from features import blocked
    if blocked("wed"):
        return 0
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        datefmt="%H:%M:%S")
    cfg = Config(args.config)
    if err := cfg.validate():
        log.error("%s", err)
        return 1
    try:
        for line in run(cfg, args.dry_run, not args.no_tasks,
                        not args.no_draw, not args.no_claim, args.max_draws):
            print(line)
        return 0
    except Exception as e:
        msg = str(e)
        if "appTokenLogin" in msg or "票据" in msg or "过期" in msg:
            log.error("登录失败：%s", msg.split("——")[0].strip())
            log.error("app_token 约 30~46 分钟寿命，请重新抓包导入后再运行。")
        else:
            log.exception("周三充值日执行失败: %s", e)
        if not args.dry_run:
            notify(cfg, "周三充值日执行失败",
                   f"{msg.split('——')[0].strip()}\n手机尾号 {cfg.phone[-4:] if cfg.phone else '????'}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
