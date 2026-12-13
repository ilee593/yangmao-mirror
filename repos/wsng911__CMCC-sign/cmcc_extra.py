#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中国移动 qwhdhub 拓展活动模块（青龙版）
=======================================
来源：yuriyoung997/cmcc-auto-signin cmcc_extra.py v1.6.2
主要修复（相比本地旧版）：
  1. [BUG修复] video lottery wallet_key: remain → winRemain
     旧版 remain 恒为 0，导致追剧领福利的抽奖次数一直被当成 0 没抽
  2. [BUG修复] game666 lottery wallet_key: remain → winRemain（同上）
  3. [新增] game666 增加了抽奖配置（之前只做任务，次数攒着白浪费）
  4. [修复] OPEN_TASK_ENTRY 路径简化（上游 2026-11 更新）
  5. [移除] video lottery 中错误的 weekday=6 限制（追剧抽奖是周日，不是周六）
  6. 依赖 common.py 中的 record_award 记录抽奖获奖

用法（由 cmcc_sign.py 转发）：
  python3 cmcc_sign.py --tasks
  python3 cmcc_sign.py --games
  python3 cmcc_sign.py --games --dry-run
"""
from __future__ import annotations

import logging
import random
import re
import time
from datetime import datetime

import requests

from cmcc_sign import (
    BASE,
    LegacyTLSAdapter,
    USER_AGENT,
    api_headers,
    assert_safe_url,
    exchange_session,
)
from common import _swallow, record_award

log = logging.getLogger("cmcc_sign")

CMLIVE_BASE = "https://v.cmcc-cs.cn/cmlive/api"
CMLIVE_SOURCE_ID = "017027"
VIDEO_REFERER = ("https://v.cmcc-cs.cn/cmlive/live/feed?id=102518"
                 "&cmliveChannelId=203&belongChannelId=203&secondChannel=spr"
                 "&openSelfResearch=1&tagId=157&jtCode=1")

ACTS = {
    "saturday": {
        "name": "周六游戏中心",
        "entry": f"{BASE}/qwhdhub/diy-client/1126086939?A_C_CODE=pXMkQhEmZ7&channelId=P00000119581",
        "sign": ("POST", "/qwhdhub/api/diySaturdayGame/clockIn", {},
                 "POST", "/qwhdhub/api/diySaturdayGame/getClockInStatus"),
        "signed": lambda d: bool(d.get("signed")) or "已签到" in (d.get("message") or ""),
        "task_component": "50HQAg0-9YaSW4St7MDT",
        "lottery": {"component": "50HQAg0-9YaSW4St7MDT", "wallet_key": "remainGameVal",
                    "cost": 10, "count_key": "remain", "label": "游戏币", "stop_on_miss": True},
    },
    "video": {
        "name": "追剧领福利",
        "entry": f"{BASE}/qwhdhub/diy-client/1126082530?A_C_CODE=10hep1ZhkL&channelId=P00000119581",
        "sign": ("GET", "/qwhdhub/api/diyVideoDayRedesign/sign/doSign", None,
                 "GET", "/qwhdhub/api/diyVideoDayRedesign/sign/querySignStatus"),
        "signed": lambda d: d.get("todaySignFlag") == "1",
        "task_component": "4EC96l0-9btuobajC9Yu",
        "video_day": True,
        # ★ 修复：wallet_key 必须是 winRemain，remain 恒为 0（旧版 bug）
        # 追剧抽奖仅周日（consumeRestrictionType=1），次数过期作废 → stop_on_miss=False
        "lottery": {"component": "4EC96l0-9btuobajC9Yu", "wallet_key": "winRemain",
                    "cost": 1, "count_key": None, "weekday": 7,
                    "label": "追剧领福利", "stop_on_miss": False},
    },
    "game666": {
        "name": "全民掼蛋挑战赛",
        "entry": f"{BASE}/qwhdhub/diy-client/1126090514?A_C_CODE=aEvxYYAV3C&channelId=P00000119581",
        "sign": None,
        "task_component": "7M6vIq0-TFMj5T-ZGjks",
        # ★ 新增：之前只做任务没配抽奖，次数攒着白浪费
        # ★ 修复：wallet_key = winRemain（remain 恒为 0）
        "lottery": {"component": "7M6vIq0-TFMj5T-ZGjks", "wallet_key": "winRemain",
                    "cost": 1, "count_key": None, "label": "掼蛋次数", "stop_on_miss": False},
    },
}

# ★ 修复：OPEN_TASK_ENTRY 简化路径（上游 2026-11 更新）
OPEN_TASK_ENTRY = f"{BASE}/hlwyxhdhub/act-wedrecharge/index.html?pageId=1849008675699650560"


class ActConfig:
    def __init__(self, base_cfg, entry: str):
        self.__dict__.update(vars(base_cfg))
        self._entry = entry

    @property
    def act_url(self) -> str:
        return self._entry


def api_call(s: requests.Session, referer: str, method: str, path: str, body=None) -> dict:
    headers = api_headers(referer)
    try:
        if method == "GET":
            r = s.get(BASE + path, headers=headers, timeout=30)
        else:
            r = s.post(BASE + path, json=body or {}, headers=headers, timeout=30)
        return r.json()
    except ValueError:
        return {"code": f"HTTP_{getattr(r, 'status_code', 0)}", "msg": "响应非 JSON"}
    except requests.RequestException as e:
        return {"code": "NETWORK_ERROR", "msg": str(e)}


def run_diy_tasks(s: requests.Session, referer: str, component: str, dry_run: bool) -> str:
    resp = api_call(s, referer, "GET", f"/qwhdhub/diyTask/list/{component}")
    tasks = resp.get("data") or []
    if not tasks and resp.get("code") != "SUCCESS":
        return f"任务清单获取失败: {resp.get('code')} {resp.get('msg')}"
    todo = [t for t in tasks if t.get("taskStage") == "UNDO"]
    if dry_run or not todo:
        return f"代币任务 {len(tasks)} 个，待办 {len(todo)} 个"
    done = 0
    for t in todo:
        tid = t.get("taskId")
        if not tid:
            continue
        api_call(s, referer, "POST", f"/qwhdhub/diyTask/finish/{tid}", {})
        chk = api_call(s, referer, "GET", f"/qwhdhub/diyTask/list/{component}")
        cur = next((x for x in (chk.get("data") or []) if x.get("taskId") == tid), None)
        if cur is None or cur.get("taskStage") == "DONE":
            done += 1
        time.sleep(random.uniform(1, 2.5))
    return f"代币任务 {len(todo)} 个待办，完成 {done} 个"


def run_lottery(s: requests.Session, referer: str, cfg: dict, dry_run: bool,
                phone: str = "") -> str:
    comp = cfg["component"]
    rem = api_call(s, referer, "POST", f"/qwhdhub/diyLottery/period/remain/{comp}", {})
    if rem.get("code") != "SUCCESS":
        return f"抽奖[{cfg['label']}] 余额查询失败: {rem.get('code')} {rem.get('msg')}"
    d = rem.get("data") or {}
    wallet = d.get(cfg["wallet_key"]) or 0
    limit = d.get(cfg["count_key"]) if cfg.get("count_key") else None
    n = wallet // cfg["cost"]
    if limit is not None:
        n = min(n, int(limit))
    head = f"抽奖[{cfg['label']}] 余额 {wallet}（{cfg['cost']}/次）→ 可抽 {n} 次"
    if dry_run or n <= 0:
        return head
    now = datetime.now()
    if cfg.get("weekday") and now.isoweekday() != cfg["weekday"]:
        return f"{head}；未到窗口（周{cfg['weekday']}），本次不消耗"
    results = []
    stop_on_miss = cfg.get("stop_on_miss", True)
    for _ in range(n):
        r = api_call(s, referer, "GET", f"/qwhdhub/diyLottery/lotterySafely/{comp}")
        won = (r.get("data") or [{}])[0] if r.get("code") == "SUCCESS" else None
        if won and won.get("prizeName"):
            prize_name = won["prizeName"]
            results.append(prize_name)
            record_award(phone, cfg["label"], prize_name)
        elif r.get("code") in ("SUCCESS", "NOT_WON"):
            results.append("未中奖" + ("(停)" if stop_on_miss else ""))
            if stop_on_miss:
                break
        else:
            results.append(f"失败({r.get('code')} {r.get('msg')})")
            break
        time.sleep(random.uniform(1.2, 2.8))
    return f"{head}，抽了 {len(results)} 次: {' / '.join(results)}"


def open_task_session(cfg: ActConfig, cache: dict):
    if cache.get("s"):
        return cache["s"], cache["ref"]
    last_err = None
    for wait in (0, 3):
        if wait:
            time.sleep(wait)
        try:
            s2, ref2 = exchange_session(ActConfig(cfg, OPEN_TASK_ENTRY))
            cache.update(s=s2, ref=ref2)
            return s2, ref2
        except RuntimeError as e:
            last_err = e
    raise last_err


def open_handshake(cfg: ActConfig, cache: dict, jt_token: str, scan: int = 0) -> bool:
    try:
        s2, ref2 = open_task_session(cfg, cache)

        def get_ct():
            info = api_call(s2, ref2, "POST",
                            "/hlwyxhdhub/api/open/_pub/task/getOneTaskInfo",
                            {"jtToken": jt_token})
            d = info.get("data") or {}
            return d.get("cToken") or "", d

        ct, d = get_ct()
        if not ct:
            return False
        fin = api_call(s2, ref2, "POST",
                       "/hlwyxhdhub/api/open/_pub/task/openFinish", {"cToken": ct})
        if fin.get("code") == "SUCCESS":
            return True
        ct, d = get_ct()
        if not ct:
            return False
        time.sleep(int(d.get("scanTime") or scan or 0) + 1)
        fin = api_call(s2, ref2, "POST",
                       "/hlwyxhdhub/api/open/_pub/task/openFinish", {"cToken": ct})
        return fin.get("code") == "SUCCESS"
    except Exception as e:
        log.debug("开放平台握手失败: %s", e)
        return False


def open_finish_task(cfg: ActConfig, task: dict, cache: dict | None = None) -> bool:
    ju = str(task.get("jumpUrl") or "")
    m = re.search(r"taskToken=([^&]+)", ju)
    if not m:
        return False
    return open_handshake(cfg, cache or {}, m.group(1))


def run_mark_tasks(s: requests.Session, referer: str, cfg, dry_run: bool) -> str:
    begun = time.monotonic()
    tl = api_call(s, referer, "POST", "/qwhdhub/api/mark/task/taskList", {})
    tasks = (tl.get("data") or {}).get("tasks") or []
    ext  = [t for t in tasks if t.get("status") == 0
            and t.get("taskClasifiName") == "外部合作区"]
    todo = [t for t in tasks if t.get("status") == 0
            and t.get("taskClasifiName") != "外部合作区"]
    if dry_run or not todo:
        return (f"AI豆任务 {len(tasks)} 个，待办 {len(todo)} 个"
                f"（外部合作区 {len(ext)} 个不做）")

    open_cache: dict = {}
    got = skipped = 0
    phone = getattr(cfg, "phone", "")

    for t in [x for x in tasks if x.get("status") == 1]:
        tid = str(t.get("taskId") or "")
        aw = api_call(s, referer, "POST", "/qwhdhub/api/mark/task/getTaskAward",
                      {"taskId": tid})
        if aw.get("code") == "SUCCESS":
            n = (aw.get("data") or {}).get("awardNum")
            log.info("[AI豆] 补领 %s +%s", t.get("taskName", tid), n)
            record_award(phone, "AI豆任务", f"AI豆 +{n}" if n else "AI豆")
            got += 1
        time.sleep(random.uniform(0.2, 0.5))

    def finish(tid, ttype, hdr_referer=None):
        h = api_headers(hdr_referer) if hdr_referer else api_headers(referer)
        return s.post(BASE + "/qwhdhub/api/mark/task/finishTask",
                      json={"taskId": tid, "taskType": ttype}, headers=h, timeout=30).json()

    for t in todo:
        tid = str(t.get("taskId") or "")
        if not tid:
            continue
        ju = str(t.get("jumpUrl") or "")
        info = api_call(s, referer, "POST", "/qwhdhub/api/mark/task/taskInfo",
                        {"taskId": tid})
        d = info.get("data") or {}
        task_type  = str(d.get("taskType") or "")
        scan       = int(d.get("scanTime") or 0)
        task_token = d.get("taskToken") or ""

        done = False
        if task_token:
            done = open_handshake(cfg, open_cache, task_token, scan)
        if not done:
            r = finish(tid, task_type)
            msg = r.get("msg") or ""
            if r.get("code") != "SUCCESS" and "公众号" in msg:
                skipped += 1
                time.sleep(random.uniform(0.2, 0.5))
                continue
            if r.get("code") != "SUCCESS" and ju.startswith("https://"):
                try:
                    assert_safe_url(ju)
                    s.get(ju, timeout=15)
                    r = finish(tid, task_type, ju)
                    if r.get("code") != "SUCCESS" and scan:
                        time.sleep(min(scan, 15) + 1)
                        r = finish(tid, task_type, ju)
                except (ValueError, requests.RequestException):
                    pass
                msg = r.get("msg") or ""
            if r.get("code") != "SUCCESS" and ("特殊处理" in msg or "openFinish" in msg):
                done = open_finish_task(cfg, t, open_cache)
                if done:
                    r = {"code": "SUCCESS"}

        if done or r.get("code") == "SUCCESS":
            aw = api_call(s, referer, "POST", "/qwhdhub/api/mark/task/getTaskAward",
                          {"taskId": tid})
            n = (aw.get("data") or {}).get("awardNum") if aw.get("code") == "SUCCESS" else "?"
            log.info("[AI豆] %s +%s", t.get("taskName", tid), n)
            record_award(phone, "AI豆任务", f"AI豆 +{n}" if n else "AI豆")
            got += 1
        else:
            skipped += 1
        time.sleep(random.uniform(0.2, 0.6))

    cost = time.monotonic() - begun
    return (f"AI豆任务 {len(todo)} 个待办，完成 {got} 个，跳过 {skipped} 个"
            f"，外部合作区 {len(ext)} 个未计入，耗时 {cost:.0f}s")


def cmlive_headers(referer: str, jwt: str = "") -> dict:
    h = {"accept": "application/json, text/plain, */*",
         "origin": "https://v.cmcc-cs.cn",
         "referer": referer, "x-requested-with": "XMLHttpRequest"}
    if jwt:
        h["authorization"] = jwt
    return h


def open_cmlive_session(s: requests.Session, referer: str):
    try:
        r = s.get(f"{BASE}/qwhdhub/user/getYDRZToken",
                  params={"targetSourceId": CMLIVE_SOURCE_ID},
                  headers=api_headers(referer), timeout=30)
        ydrz = r.json().get("data") or ""
    except (ValueError, requests.RequestException) as e:
        log.warning("[视频] YDRZ 取票失败: %s", e)
        return None
    if not ydrz:
        return None
    cs = requests.Session()
    cs.trust_env = False
    cs.mount("https://", LegacyTLSAdapter())
    cs.headers.update({"user-agent": USER_AGENT, "accept-language": "zh-CN,zh-Hans;q=0.9"})
    try:
        r = cs.post(f"{CMLIVE_BASE}/user/auth/cmpassLoginByCmToken",
                    json={"cmpassToken": ydrz},
                    headers=cmlive_headers(VIDEO_REFERER, ""), timeout=30)
        resp = r.json()
    except (ValueError, requests.RequestException) as e:
        log.warning("[视频] 视频站登录失败: %s", e)
        return None
    jwt = resp.get("object") if isinstance(resp.get("object"), str) else ""
    if resp.get("rtnCode") != "0" or not jwt:
        log.warning("[视频] 视频站登录被拒: %s %s", resp.get("rtnCode"), resp.get("rtnMsg"))
        return None
    return cs, jwt


def cmlive_get(cs, jwt: str, path: str, params: dict, referer: str) -> dict:
    try:
        r = cs.get(f"{CMLIVE_BASE}{path}", params=params,
                   headers=cmlive_headers(referer, jwt), timeout=30)
        return r.json()
    except ValueError:
        return {"rtnCode": f"HTTP_{getattr(r, 'status_code', 0)}", "rtnMsg": "响应非 JSON"}
    except requests.RequestException as e:
        return {"rtnCode": "NETWORK_ERROR", "rtnMsg": str(e)}


def run_video_day(s: requests.Session, referer: str, dry_run: bool) -> str:
    r = api_call(s, referer, "GET",
                 "/qwhdhub/api/diyVideoDayRedesign/task/queryDiyVideoTask")
    data = r.get("data") or {}
    if r.get("code") != "SUCCESS":
        return f"视频任务清单获取失败: {r.get('code')} {r.get('msg')}"
    todo = [t for t in (data.get("undoTodayTaskList") or [])
            if t.get("taskStage") == "UNDO"
            and int(t.get("todayRemain") or 0) > 0]
    if not todo:
        return "视频任务今日已完成"
    if dry_run:
        return f"视频任务待办 {len(todo)} 个（正式运行自动完成）"
    opened = open_cmlive_session(s, referer)
    if not opened:
        return "视频任务失败：视频站登录未成功"
    cs, jwt = opened
    results = []
    ok_count = 0
    for _ in range(5):
        r = api_call(s, referer, "GET",
                     "/qwhdhub/api/diyVideoDayRedesign/task/queryDiyVideoTask")
        if r.get("code") != "SUCCESS":
            break
        todo = [t for t in ((r.get("data") or {}).get("undoTodayTaskList") or [])
                if t.get("taskStage") == "UNDO" and int(t.get("todayRemain") or 0) > 0]
        if not todo:
            break
        task = todo[0]
        name = task.get("name") or "看精彩视频"
        jt = str(task.get("param") or "")
        if not jt.startswith("QWHD_") and task.get("taskId"):
            jt = "QWHD_" + str(task["taskId"])
        if not jt:
            results.append(f"{name} 缺少 jtToken")
            break
        ref = VIDEO_REFERER + "&jtToken=" + jt
        info = cmlive_get(cs, jwt, "/advert/lottery/getFiveMinuteTaskInfo",
                          {"token": jt}, ref)
        obj = info.get("object") or {}
        d = obj.get("data") or {}
        if info.get("rtnCode") != "0" or obj.get("code") != "SUCCESS" or not d:
            results.append(f"{name} 失败: {info.get('rtnCode')} {obj.get('msg')}")
            break
        status = str(d.get("status") or "")
        if status == "0":
            results.append(f"{name} 已完成")
            ok_count += 1
            time.sleep(1)
            continue
        if status != "1":
            results.append(f"{name} 状态异常(status={status})")
            break
        ctoken = d.get("cToken") or ""
        if not ctoken:
            results.append(f"{name} 未下发 cToken")
            break
        fin = cmlive_get(cs, jwt, "/advert/lottery/fiveMinuteTaskFinish",
                         {"token": ctoken}, ref)
        fobj = fin.get("object") or {}
        if fin.get("rtnCode") == "0" and fobj.get("data"):
            results.append(f"{name} 完成 ✓")
            ok_count += 1
        else:
            results.append(f"{name} 上报失败: {fin.get('rtnCode')} {fobj.get('msg')}")
            break
        time.sleep(1)

    detail = "；".join(results) if results else "今日已完成"
    return f"视频任务：{detail}" + (f"（完成 {ok_count} 次）" if ok_count > 1 else "")


def run_games(cfg, dry_run: bool) -> list[str]:
    lines = []
    phone = getattr(cfg, "phone", "")
    for key, act in ACTS.items():
        s, referer = exchange_session(ActConfig(cfg, act["entry"]))
        log.info("[%s] 会话建立成功", act["name"])
        if act["sign"]:
            do_method, do_path, do_body, q_method, q_path = act["sign"]
            st = api_call(s, referer, q_method, q_path,
                          {} if q_method == "POST" else None)
            data = st.get("data") or {}
            if act["signed"](data):
                lines.append(f"{act['name']}: 今日已打卡")
            elif dry_run:
                lines.append(f"{act['name']}: [dry-run] 今日未打卡")
            else:
                r = api_call(s, referer, do_method, do_path, do_body)
                ok = r.get("code") == "SUCCESS" or "已签" in (r.get("msg") or "")
                lines.append(f"{act['name']}: 打卡{'成功' if ok else '失败 ' + str(r.get('msg'))}")
        if act.get("task_component"):
            lines.append(f"{act['name']} {run_diy_tasks(s, referer, act['task_component'], dry_run)}")
        if act.get("video_day"):
            lines.append(f"{act['name']} {run_video_day(s, referer, dry_run)}")
        if act.get("lottery"):
            lines.append(f"{act['name']} {run_lottery(s, referer, act['lottery'], dry_run, phone)}")
        time.sleep(random.uniform(1.5, 4))
    return lines
