"""Persist account statistics and interpret sign-in script output."""

import re
import threading
from datetime import datetime

from cmcc_platform.paths import dashboard_data_dir
from common import parse_result, seed_platform_stats, stats_key, update_json


TODAY = lambda: datetime.now().strftime("%Y-%m-%d")
STATS_LOCK = threading.Lock()


# stats.json 里每个账号的字段口径：
#   flow_mb_total / tasks_done_total / feeds_total —— 累计量
#   sign_days / today_signed_qwhd / today_signed_bass —— 签到状态
#   fodder / stage / fb_exchange —— BASS 实时状态
#   token_qwhd / token_bass —— ok / expired / empty
#   last_reward / last_run / history[{date, flow_mb, tasks, feeds}]


def update_stats(key: str, **kw):
    """更新某账号的统计字段。

    跨进程加锁：计划任务与一键签到是不同进程，threading.Lock 管不到，
    不加锁会整份互相覆盖（原子写只防半截文件，不防丢更新）。
    """
    with STATS_LOCK:
        update_json(dashboard_data_dir() / "stats.json", lambda st: seed_platform_stats(st, key).update(kw))


def bump_daily(key: str, flow_mb: float = 0, tasks: int = 0, feeds: int = 0):
    """把当日领取量记入 history（同日累加）。"""
    def mutate(st):
        a = seed_platform_stats(st, key)
        hist = a.setdefault("history", [])
        today = TODAY()
        row = next((h for h in hist if h.get("date") == today), None)
        if row is None:
            row = {"date": today, "flow_mb": 0.0, "tasks": 0, "feeds": 0}
            hist.append(row)
        row["flow_mb"] = round(row.get("flow_mb", 0) + flow_mb, 1)
        row["tasks"] = row.get("tasks", 0) + tasks
        row["feeds"] = row.get("feeds", 0) + feeds
        a["history"] = hist[-45:]
        if flow_mb:
            a["flow_mb_total"] = round(a.get("flow_mb_total", 0) + flow_mb, 1)
        if tasks:
            a["tasks_done_total"] = a.get("tasks_done_total", 0) + tasks
        if feeds:
            a["feeds_total"] = a.get("feeds_total", 0) + feeds
    with STATS_LOCK:
        update_json(dashboard_data_dir() / "stats.json", mutate)


def delete_stats(plat: str, key: str):
    """清除删号时对应的平台键和旧版裸键。"""
    def mutate(stats):
        for k in (stats_key(plat, key), stats_key("qwhdhub", key),
                  stats_key("BASS", key), key):
            stats.pop(k, None)
    update_json(dashboard_data_dir() / "stats.json", mutate, default={})


def _apply_qwhd_result(key: str, r: dict):
    """用脚本输出的结构化结果更新统计（首选路径，不依赖日志文案）。"""
    upd = {"last_run": datetime.now().strftime("%m-%d %H:%M")}
    if r.get("sign_days") is not None:
        upd["sign_days"] = r["sign_days"]
    if r.get("today_signed"):
        upd["today_signed_qwhd"] = TODAY()
    if r.get("last_reward"):
        upd["last_reward"] = r["last_reward"]
    # token=error 是网络/入口异常，不能据此判凭证失效
    if r.get("token") in ("ok", "expired"):
        upd["token_qwhd"] = r["token"]
    update_stats(key, **upd)
    flow = float(r.get("flow_mb") or 0)
    if not (flow > 0 and r.get("today_signed")):
        flow = 0.0  # 流量仅在今日已签到时计入
    tasks = max(int(r.get("tasks") or 0), 0)  # AI豆 + 拓展活动真实完成数，与签到状态无关
    if flow > 0 or tasks > 0:
        bump_daily(key, flow_mb=flow, tasks=tasks)


def _apply_bass_result(key: str, r: dict):
    """用脚本输出的结构化结果更新统计（首选路径，不依赖日志文案）。"""
    upd = {"last_run": datetime.now().strftime("%m-%d %H:%M")}
    if r.get("fodder") is not None:
        upd["fodder"] = r["fodder"]
    if r.get("stage"):
        upd["stage"] = r["stage"]
    if r.get("fb_exchange"):
        upd["fb_exchange"] = r["fb_exchange"]
    if r.get("today_signed"):
        upd["today_signed_bass"] = TODAY()
    if r.get("last_reward"):
        upd["last_reward"] = r["last_reward"]
    # idle=本地短路，本轮根本没发请求，不能据此说 token 有效
    if r.get("token") in ("ok", "expired") and not r.get("idle"):
        upd["token_bass"] = r["token"]
    update_stats(key, **upd)
    flow = float(r.get("flow_mb") or 0)
    tasks = int(r.get("tasks") or 0)
    feeds = int(r.get("feeds") or 0)
    if flow or tasks or feeds:
        bump_daily(key, flow_mb=flow, tasks=tasks, feeds=feeds)


def parse_qwhd_output(key: str, text: str):
    r = parse_result(text)
    if r and r.get("plat") == "qwhd":
        _apply_qwhd_result(key, r)
        return
    _parse_qwhd_legacy(key, text)


def parse_seckill_output(key: str, text: str):
    """秒杀结果解析：只取奖品名，填进「最近奖品」。

    真正的收益统计走 common.record_award（脚本自己写 awards.json），
    这里只负责让账号卡片上的「最近奖品」也显示秒杀券。
    """
    r = parse_result(text)
    if not r or r.get("plat") != "seckill":
        return
    if r.get("last_reward"):
        update_stats(key, last_reward=r["last_reward"])


def _parse_qwhd_legacy(key: str, text: str):
    """兜底：旧版脚本没有 @@RESULT 行时，仍按日志文案解析。"""
    upd = {}
    m = re.search(r"当前累计签到 (\S+) 天，今日(已签|未签)", text)
    if m:
        upd["sign_days"] = m.group(1)
        if m.group(2) == "已签":
            upd["today_signed_qwhd"] = TODAY()
    m = re.search(r"签到成功！累计 (\S+) 天", text)
    if m:
        upd["sign_days"] = m.group(1)
        upd["today_signed_qwhd"] = TODAY()
    if "今日已签到" in text:
        upd["today_signed_qwhd"] = TODAY()
    # 奖品 → 流量 MB
    flow = 0.0
    for m in re.finditer(r"获得奖品[:：]\s*(.+)", text):
        line = m.group(1)
        upd["last_reward"] = line.strip()
        mm = re.search(r"(\d+(?:\.\d+)?)\s*(MB|M\b)", line, re.I)
        if mm:
            flow += float(mm.group(1))
        mm = re.search(r"(\d+(?:\.\d+)?)\s*GB", line, re.I)
        if mm:
            flow += float(mm.group(1)) * 1024
    # token 失效判断：
    # 「jwt 续期失败(APP登录状态已过期)」是常态提示，紧接着会回落 appTokenLogin
    # 并「活动会话建立成功」，此时 token 依然可用，不能算失效。
    session_ok = "活动会话建立成功" in text
    if "appTokenLogin 失败" in text and not session_ok:
        upd["token_qwhd"] = "expired"
    elif session_ok or upd.get("sign_days") is not None:
        upd["token_qwhd"] = "ok"
    if "领奖" in text:
        upd["last_run"] = datetime.now().strftime("%m-%d %H:%M")
    if upd:
        update_stats(key, **upd)
    if flow > 0 and upd.get("today_signed_qwhd") == TODAY():
        bump_daily(key, flow_mb=flow)


def parse_bass_output(key: str, text: str):
    r = parse_result(text)
    if r and r.get("plat") == "bass":
        _apply_bass_result(key, r)
        return
    _parse_bass_legacy(key, text)


def _parse_bass_legacy(key: str, text: str):
    """兜底：旧版脚本没有 @@RESULT 行时，仍按日志文案解析。"""
    upd = {}
    m = re.search(r"饲料\s*(\d+)\s+今日已喂\s*(\d+) 次", text)
    if m:
        upd["fodder"] = int(m.group(1))
    m = re.search(r"签到：今日(已签|未签)\s*循环第 (\S+) 天", text)
    if m:
        if m.group(1) == "已签":
            upd["today_signed_bass"] = TODAY()
    m = re.search(r"阶段：(\S+)\s+饲料 (\d+)/(\d+)", text)
    if m:
        upd["stage"] = f"{m.group(1)} {m.group(2)}/{m.group(3)}"
        upd.setdefault("fodder", None)
    m = re.search(r"流量银行：可兑 (\d+(?:\.\d+)?)(MB|GB)", text)
    if m:
        upd["fb_exchange"] = m.group(1) + m.group(2)
    m = re.search(r"流量银行现可兑 (\d+(?:\.\d+)?)(MB|GB)", text)
    if m:
        upd["fb_exchange"] = m.group(1) + m.group(2)
    if "token 失效" in text:
        upd["token_bass"] = "expired"
    elif upd:
        upd["token_bass"] = "ok"
    # 阶段奖励奖品：cmcc_fj.py 输出「领到：0.5元话费券」/「领到：500MB月包券」
    flow = 0.0
    for m in re.finditer(r"领到：\s*(.+)", text):
        line = m.group(1).strip()
        if not line or "未返回" in line:
            continue
        upd["last_reward"] = line
        mm = re.search(r"(\d+(?:\.\d+)?)\s*MB", line, re.I)
        if mm:
            flow += float(mm.group(1))
        mm = re.search(r"(\d+(?:\.\d+)?)\s*GB", line, re.I)
        if mm:
            flow += float(mm.group(1)) * 1024
    # 完成任务计数（doTask / fb任务 成功行；common.show 用 ✓，旧版用 OK）
    tasks = len(re.findall(r"(?:OK|✓)\s+(?:doTask|fb任务)", text))
    # 喂养次数（「✓ 喂养 1/11」这类行）
    feeds = len(re.findall(r"(?:OK|✓)\s+喂养", text))
    upd["last_run"] = datetime.now().strftime("%m-%d %H:%M")
    if upd:
        update_stats(key, **upd)
    if tasks or flow or feeds:
        bump_daily(key, flow_mb=flow, tasks=tasks, feeds=feeds)
