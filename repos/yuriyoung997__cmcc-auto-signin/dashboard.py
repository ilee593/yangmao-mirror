#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dashboard.py —— 中国移动自动签到 · 图形控制台（Web 版）

启动后自动打开浏览器 http://127.0.0.1:8765
仅用 Python 标准库（http.server），无新增依赖。

功能：
  * 总览仪表盘：每个号码一张卡片 —— 累计领流量(MB)、完成任务数、连签天数、
    今日签到状态、饲料余额、流量银行可兑、Token 状态，全部大数字展示 + 7 天历史
  * 一键操作：签到（全部/单号/单平台）、BASS 任务、消消乐、状态刷新（dry-run 拉实时数据）
  * Token 管理：qwhdhub 短信登录向导（图形验证码内嵌显示）、HAR 导入、BASS token 保存
  * 定时任务：查询/注册/注销 Windows 计划任务
  * 实时日志控制台 + 历史统计持久化（gui_data/stats.json）

放置：与 run_all.py 同目录，双击 run_gui.bat 或 python dashboard.py
"""

from __future__ import annotations

import argparse
import contextlib
import copy as _copy_mod
import hashlib
import importlib.util
import io
import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import urllib.request
from urllib.parse import urlparse, parse_qs
from typing import NamedTuple

from common import (PLAT_STATS_FIELDS, VERSION, _swallow, account_configs, assert_safe_url, atomic_write_json,
                    child_cmd, known_dead, load_global_settings, load_policy,
                    pushplus_token_ok, save_global_settings, save_policy,
                    stats_key, swallowed_diagnostics, update_json)
import region
import webauth
from cmcc_platform.paths import dashboard_data_dir, dashboard_data_root
from stats_store import (  # noqa: F401 - 兼容出口：dashboard.update_stats 等旧调用继续可用
    STATS_LOCK, TODAY, _apply_bass_result, _apply_qwhd_result,
    _parse_bass_legacy, _parse_qwhd_legacy, bump_daily, delete_stats,
    parse_bass_output, parse_qwhd_output, parse_seckill_output, update_stats,
)

# PyInstaller 冻结后 __file__ 指向临时解压目录，BASE 改用 exe 所在目录（项目根）
if getattr(sys, "frozen", False):
    BASE = Path(sys.executable).resolve().parent
else:
    BASE = Path(__file__).resolve().parent
_DEFAULT_BASE = BASE


def _data_root() -> Path:
    return dashboard_data_root(BASE, _DEFAULT_BASE)


def _data_dir() -> Path:
    return dashboard_data_dir(_data_root)


# 估算口径：一次人工签到（开App/切号/点任务/领奖励）约 5 分钟，自动化跑一轮即节省该时间
MANUAL_MIN_PER_RUN = 5
PORT = int(os.environ.get("CMCC_DASH_PORT", "8765"))
IS_WIN = os.name == "nt"


# ======================================================================
# 监听地址与远程访问（默认仍只监听 127.0.0.1，行为与之前一致）
# ======================================================================
#
# 远程/容器部署时允许改绑定地址，但非回环地址必须提供 Bearer token，
# 且每个请求（含 GET）都要同时通过 Host/Origin 白名单与 token 校验。
# 白名单必须显式配置，绝不从请求头推导（见 docs/audit/security.md）。
DEFAULT_HOST = "127.0.0.1"
TOKEN_ENV = "CMCC_DASH_TOKEN"
TOKEN_FILE_ENV = "CMCC_DASH_TOKEN_FILE"
AUTHORITY_ENV = "CMCC_DASH_TRUSTED_AUTHORITIES"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1")


class ServerAuth(NamedTuple):
    """每个服务实例的请求策略：默认仅本机、无 token。"""
    remote: bool = False
    token: str = ""
    authorities: frozenset = frozenset()


LOCAL_AUTH = ServerAuth()


class ServerConfig(NamedTuple):
    host: str
    port: int
    token: str
    remote: bool
    authorities: frozenset


def _is_loopback(host: str) -> bool:
    """判断绑定地址是否为本机回环（与 webauth.bind_policy 口径一致）。"""
    value = str(host or "").strip()
    try:
        return ipaddress.ip_address(value.strip("[]")).is_loopback
    except ValueError:
        return value.lower() == "localhost"


def load_token(explicit=None, env=None) -> str:
    """按「显式参数 > 文件 > 环境变量」取 token；只读取，不打印。"""
    if explicit:
        return explicit.strip()
    env = os.environ if env is None else env
    path = str(env.get(TOKEN_FILE_ENV) or "").strip()
    if path:
        try:
            return Path(path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ValueError(f"无法读取 token 文件 {path}：{exc}") from exc
    return str(env.get(TOKEN_ENV) or "").strip()


def default_authorities(host: str, port: int) -> tuple:
    """远程模式的默认白名单：绑定地址 + 回环地址（含端口）。

    局域网里通过 NAS 域名/IP 访问时，仍要显式追加
    CMCC_DASH_TRUSTED_AUTHORITIES（如 nas.example:8765），否则拒绝。
    """
    allowed = {host, f"{host}:{port}"}
    for loop in LOOPBACK_HOSTS:
        allowed.add(loop)
        allowed.add(f"{loop}:{port}")
    return tuple(sorted(allowed))


def build_server_config(host=DEFAULT_HOST, port=None, token=None,
                        authorities=None) -> ServerConfig:
    """校验并构造监听配置；非回环绑定缺 token 时抛 ValueError（拒绝启动）。"""
    host = (host or DEFAULT_HOST).strip()
    port = PORT if port is None else int(port)
    token = load_token() if token is None else str(token).strip()
    # bind_policy 是唯一的准入判断：远程 + 空 token 直接抛错。
    webauth.bind_policy(host, token)
    remote = not _is_loopback(host)
    if remote:
        if isinstance(authorities, str):
            authorities = [x.strip() for x in authorities.split(",") if x.strip()]
        allowed = tuple(authorities or default_authorities(host, port))
    else:
        allowed = ()
    return ServerConfig(host, port, token, remote, frozenset(allowed))


def server_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="中国移动自动签到 · Web 控制台")
    parser.add_argument("--host", default=os.environ.get("CMCC_DASH_HOST", DEFAULT_HOST),
                        help="监听地址（默认 127.0.0.1；非回环必须提供 token）")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("CMCC_DASH_PORT", str(PORT))),
                        help=f"监听端口（默认 {PORT}）")
    parser.add_argument("--trusted-authority", dest="authorities", action="append",
                        metavar="HOST[:PORT]",
                        help="允许的 Host/Origin 白名单，可重复；也可用环境变量 "
                             f"{AUTHORITY_ENV}（逗号分隔）")
    return parser


def resolve_server_config(args) -> ServerConfig:
    authorities = args.authorities
    if authorities is None:
        raw = os.environ.get(AUTHORITY_ENV, "")
        authorities = [x.strip() for x in raw.split(",") if x.strip()]
    return build_server_config(args.host, args.port, load_token(), authorities)

from cmcc_platform.process import NO_WINDOW, popen_task, pythonw as platform_pythonw, terminate  # noqa: F401 - popen_task/terminate 保留为兼容出口
from cmcc_platform import current as current_scheduler
from cmcc_platform.scheduler import WindowsScheduler, sched_start, valid_hhmm

# 冻结成 exe 后任务脚本交给系统 Python 跑。缺 Python / 缺 requests 时，
# 早先只在日志里吐「[WinError 2] 系统找不到指定的文件」，用户看不懂也没法自救，
# 所以这里提前检查并给出可照做的说明。源码运行时解释器与 requests 必然可用。
_PREFLIGHT = {"at": 0.0, "ok": True, "msg": ""}


def preflight(force=False):
    """检查任务脚本能否执行，返回 (ok, 人话说明)。结果缓存 5 分钟。

    打包后的 exe 自己就能解释执行任务脚本（`exe --run-script xxx.py`），
    所以这里**不再要求系统装 Python**，只确认脚本文件躺在项目目录里。
    早先的做法是 `shutil.which("python")`，没装 Python 的机器上双击能开界面、
    一点执行就报错，用户完全不知道该怎么办。
    """
    if not getattr(sys, "frozen", False):
        return True, ""
    now = time.time()
    if not force and _PREFLIGHT["at"] and now - _PREFLIGHT["at"] < 300:
        return _PREFLIGHT["ok"], _PREFLIGHT["msg"]

    need = ["cmcc_sign.py", "cmcc_fj.py", "run_all.py"]
    missing = [n for n in need if not (BASE / n).is_file()]
    if missing:
        ok = False
        msg = ("缺少任务脚本：" + "、".join(missing) + "\n\n"
               "本程序要和 cmcc_sign.py、cmcc_fj.py 等脚本放在同一个目录里"
               "（也就是项目根目录）。\n"
               "请把 exe 移回项目文件夹后重开。")
    else:
        ok, msg = True, ""
    _PREFLIGHT.update(at=now, ok=ok, msg=msg)
    return ok, msg


def _busy_err() -> str:
    """单任务槽被占时的说明。要讲清「在跑什么、怎么办」，不能只说「可能正忙」。"""
    label = str(getattr(RUNNER, "label", "") or "")
    return (f"正在运行「{label}」，请等它结束，或点右上角「停止」"
            if label else "有任务正在运行，请等它结束，或点右上角「停止」")


def _start(label, cmd, parser=None, shell=False, need_py=True) -> dict:
    """所有「起一个任务」的动作共用：成功返回 ok，被占/环境不行返回可照做的原因。

    need_py=False 用于只跑 PowerShell 的计划任务操作：没装 Python 也该能注销任务。
    """
    if need_py:
        ok, msg = preflight()
        if not ok:
            return {"ok": False, "err": msg}
    started = RUNNER.start(label, cmd, parser=parser, shell=shell)
    if started:
        return {"ok": started}
    return {"ok": False, "err": _busy_err()}


# ======================================================================
# 文件读取缓存
# ======================================================================
#
# /api/state 在任务运行时每秒被轮询一次，而 build_state() 每次都要重读
# stats.json、awards.json、policy.json、settings.json 等文件。这些文件
# 只在任务结束时变化，反复解析纯属浪费。这里按 (路径, mtime_ns, size) 缓存，
# 文件一变签名就变、缓存自然失效；文件删除时签名是 None，同样能命中/失效。
#
# 两条铁律：
#   1. 默认返回深拷贝；只有「只读、随即序列化」的 /api/state 路径传 copy=False
#      共享缓存对象 —— 深拷贝比 json.loads 还慢（实测约 4 倍），每秒轮询全拷一遍
#      反而比不缓存更慢。build_state 会就地改 stats 条目，所以 stats 单独逐条浅拷；
#   2. 依赖「今天」的派生结果（月度合计、到账台账的 today/month）不进缓存，
#      每次请求现算，跨天自然更新。

_READ_CACHE = {}
_READ_CACHE_LOCK = threading.Lock()
_READ_CACHE_MAX = 128
# (mtime_ns, size) 不是万能的：低精度时间戳 + 同大小替换可能签名不变。
# 外部进程（任务子进程）写的文件最多晚 30 秒被看到；本进程的写操作走
# do_action，结束后整表失效，保存完立刻读必是新值。
_READ_CACHE_MAX_AGE = 30.0


def _invalidate_read_cache():
    with _READ_CACHE_LOCK:
        _READ_CACHE.clear()


def _file_sig(p: Path):
    """文件签名；不存在返回 None（「不存在」本身也可缓存）。"""
    try:
        st = os.stat(p)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _cache_lookup(key, sig, copy=True):
    with _READ_CACHE_LOCK:
        ent = _READ_CACHE.get(key)
        if (ent is not None and ent[0] == sig
                and time.monotonic() - ent[2] < _READ_CACHE_MAX_AGE):
            return True, (_copy_mod.deepcopy(ent[1]) if copy else ent[1])
    return False, None


def _cache_store(key, sig, value):
    with _READ_CACHE_LOCK:
        if len(_READ_CACHE) >= _READ_CACHE_MAX and key not in _READ_CACHE:
            _READ_CACHE.pop(next(iter(_READ_CACHE)))   # 简单 FIFO，防止无限增长
        _READ_CACHE[key] = (sig, value, time.monotonic())


def _cached_json(p, default=None, copy=True):
    """读 json 并按文件签名缓存解析结果。缺失/损坏回退默认值。

    copy=False 返回缓存里的同一个对象，调用方**绝不能修改**它。
    """
    p = Path(p)
    key = ("json", str(p))
    sig = _file_sig(p)
    hit, val = _cache_lookup(key, sig, copy)
    if hit:
        return val
    ok = True
    try:
        val = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        val = default if default is not None else {}
    except Exception:
        # 占用/权限/写了一半：本次回退默认值，但不缓存，下次轮询重读
        val = default if default is not None else {}
        ok = False
    if ok and _file_sig(p) == sig:  # 读的瞬间文件又变了，就不缓存，下次重读
        _cache_store(key, sig, val)
    return _copy_mod.deepcopy(val) if copy else val


def _cached_value(p, compute, copy=True):
    """把 compute() 的结果按 p 的文件签名缓存（返回深拷贝）。

    用于「读文件 + 加工」的读取函数（load_policy / load_awards 等）：
    文件没变就不必再解析、再重算一遍。
    """
    key = ("value", str(p), compute)
    sig = _file_sig(p)
    hit, val = _cache_lookup(key, sig, copy)
    if hit:
        return val
    val = compute()
    if _file_sig(p) == sig:
        _cache_store(key, sig, val)
    return _copy_mod.deepcopy(val) if copy else val


def _cached_policy(copy=True) -> dict:
    return _cached_value(_common_for_awards().POLICY_FILE, load_policy, copy)


def _cached_settings(copy=True) -> dict:
    return _cached_value(_common_for_awards().GLOBAL_SETTINGS_FILE, load_global_settings, copy)


# ======================================================================
# 统计存储
# ======================================================================

def load_stats() -> dict:
    return _cached_json(_data_dir() / "stats.json", {})


def load_runs() -> list:
    try:
        return json.loads((_data_dir() / "runs.json").read_text(encoding="utf-8"))
    except Exception:
        return []


def efficiency() -> dict:
    runs = load_runs()
    total = len(runs)
    ok = sum(1 for r in runs if r.get("ok"))
    sec = sum(float(r.get("sec") or 0) for r in runs)
    today = TODAY()
    today_runs = [r for r in runs if str(r.get("ts", "")).startswith(today)]
    return {
        "total_runs": total,
        "ok_runs": ok,
        "success_rate": round(ok * 100.0 / total, 1) if total else None,
        "machine_sec": round(sec),
        "saved_min": ok * MANUAL_MIN_PER_RUN,
        "today_runs": len(today_runs),
        "recent": runs[-12:][::-1],
    }


# ======================================================================
# 配置扫描
# ======================================================================

def load_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _pythonw() -> str:
    return platform_pythonw()


# 设备指纹摘要用的字段（只取「同一台设备」的判定依据，不含 ak/ua 等）
_DEVICE_FINGERPRINT_KEYS = ("sn", "imei", "cid", "ctid")
# xk_shared_with 最多列几个（界面只做互踢预警，列全了反而看不清）
XK_SHARED_MAX = 5


def _device_group(device) -> str:
    """设备指纹摘要（sha256 前 10 位）。

    只给前端做「同设备分组 / 互踢预警」，**不暴露 imei / cid 原值**；
    指纹字段全空时返回空串（该号没导入过设备）。
    """
    if not isinstance(device, dict):
        return ""
    parts = [str(device.get(k) or "").strip() for k in _DEVICE_FINGERPRINT_KEYS]
    if not any(parts):
        return ""
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:10]


def _device_model(device) -> str:
    """机型标识（如 iPhone11,6）。

    只放行「看起来像机型名」的值：像 imei / cid 那样的长十六进制串一律不给，
    免得配置里把标识塞进 sn 时把它原样吐给页面。
    """
    if not isinstance(device, dict):
        return ""
    sn = str(device.get("sn") or "").strip()
    if not sn or len(sn) > 32:
        return ""
    if re.fullmatch(r"[0-9A-Fa-f]{16,}", sn):        # imei / cid 这类标识，不给
        return ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ,._\-]*", sn):
        return ""
    return sn


def scan_accounts():
    """返回 [{key, plat, file, phone, token_state}]

    推送状态按实际生效口径显示：设置页的全局配置对所有账号生效
    （common.collect_notify_settings：全局 > 单账号），所以全局配了 PushPlus，
    每个账号都该显示「已配置」，不能逼用户一个账号一个账号重复填。
    """
    out = []
    xk_rows = []          # (xk, out 下标)：算「谁和谁共用同一个 xk」用
    gs = _cached_settings(copy=False) or {}     # 只读
    for plat, d, field in (("qwhdhub", _data_root() / "configs", "app_token"),
                           ("BASS", _data_root() / "configs_fj", "bearer_token")):
        if not d.exists():
            continue
        for f in account_configs(d):
            cfg = load_json(f) or {}
            tok = str(cfg.get(field) or "")
            state = "empty" if (not tok or "<" in tok) else "filled"
            # 只报「有没有配推送」，不把 Bark 地址 / SendKey 本身吐给页面
            prov, city = region.of_config(cfg)
            device = cfg.get("device")
            out.append({"key": f.stem, "plat": plat, "file": str(f.relative_to(_data_root())),
                        "phone": str(cfg.get("phone") or ""), "token_state": state,
                        "province_code": prov, "city_code": city,
                        "region": region.label(prov, city) if prov else "",
                        "account_type": "global" if cfg.get("account_type") == "global" else "normal",
                        "has_bark": bool(str(gs.get("bark_url") or cfg.get("bark_url") or "").strip()),
                        "has_sendkey": bool(str(gs.get("serverchan_sendkey") or
                                                cfg.get("serverchan_sendkey") or "").strip()),
                        "has_pushplus": bool(str(gs.get("pushplus_token") or
                                                 cfg.get("pushplus_token") or "").strip()),
                        # 设备分组 / 互踢预警用的只读脱敏元数据（不暴露 imei、cid、xk 原值）
                        "device_group": _device_group(device),
                        "device_model": _device_model(device),
                        "xk_shared_with": []})
            xk = str(cfg.get("xk") or "").strip()
            if xk:
                xk_rows.append((xk, len(out) - 1))
    # 共用同一个 xk 的其它账号（不含自身，排序，最多 XK_SHARED_MAX 个）
    by_xk = {}
    for xk, idx in xk_rows:
        by_xk.setdefault(xk, []).append(idx)
    for idxs in by_xk.values():
        if len(idxs) < 2:
            continue
        for idx in idxs:
            others = sorted({out[j]["key"] for j in idxs if j != idx})
            out[idx]["xk_shared_with"] = others[:XK_SHARED_MAX]
    # 地区只在全国签到配置里有（抓包导入写入）；同号的福建活动配置借用它显示
    known = {a["phone"]: a for a in out if a["phone"] and a["province_code"]}
    for a in out:
        src = known.get(a["phone"])
        if not a["province_code"] and src:
            a.update({k: src[k] for k in ("province_code", "city_code", "region")})
        # 该号能参加的地区活动（按 region.ACTIVITIES 登记表匹配；全国活动不列）
        a["regional_activities"] = [region.activity(x)["name"] for x in
                                    region.regional_for(a["province_code"], a["city_code"])]
    return out


# ======================================================================
# 输出解析 —— 把脚本 stdout 变成统计数字
# ======================================================================

def parse_luck_output(_key: str, text: str):
    """抽奖失败（尤其 401 未登陆）在页面上说清原因，别让用户以为点了没反应。

    抽奖面板只展示 luck_state.json 里的成功记录，失败时那个文件不更新，
    页面看起来就是「什么都没发生」。这里从脚本 stdout 里捞出失败行，
    直接推到控制台；用户点在「日志」页就能看到，不必猜。
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    fails = [ln for ln in lines if "code=401" in ln or "未登陆" in ln or "token 失效" in ln]
    if not fails:
        return
    RUNNER.push("⚠ 抽奖未执行：福建 bearer 未登陆/已失效（401）。")
    RUNNER.push("  注意这跟全国签到的 token 是两套票——HAR 有效只说明全国那边能用。")
    RUNNER.push("  要重新抓一次：手机打开「福建移动 App → 优惠专区/签到有礼」活动页让它加载完，再导出 HAR 导入。")
    for ln in fails[:6]:
        RUNNER.push("  " + ln)


# ======================================================================
# 后台任务运行器（全局单任务，日志缓冲 + 完成回调解析）
# ======================================================================
# 在原来的初始化位置导入，共用 task_runner 中的单个实例和控制台日志。
from task_runner import DEFAULT_STEP_TIMEOUT, RUNNER, RUNS_LOCK, TaskRunner, append_run  # noqa: E402,F401


def py(*args):
    """构造子脚本命令。

    冻结成 exe 后由 exe 自己带 --run-script 解释执行，**不再依赖系统 Python**；
    源码运行时仍走 python xxx.py。共用 common.child_cmd，两条路径不会走岔。
    """
    if not args:
        return []
    return child_cmd(args[0], *args[1:])


# ======================================================================
# 动作
# ======================================================================

CONF_DIRS = ("configs", "configs_fj")


def safe_conf_path(rel):
    """把前端传来的配置路径限制在 configs/ 与 configs_fj/ 内，非法返回 None。

    早先直接 BASE / rel：传绝对路径会整个覆盖 BASE，传 ..\\.. 能读写项目外任意
    文件，而 /api/bass_cfg 只脱敏 bearer_token，app_token 会明文吐出去。
    """
    rel = str(rel or "").replace("\\", "/").strip()
    parts = rel.split("/")
    if len(parts) != 2 or parts[0] not in CONF_DIRS:
        return None
    name = parts[1]
    if (not name.endswith(".json") or name.startswith(".")
            or not re.fullmatch(r"[A-Za-z0-9_\-.]+", name)):
        return None
    f = (_data_root() / parts[0] / name).resolve()
    root = (_data_root() / parts[0]).resolve()
    return f if root in f.parents else None


def safe_project_path(p):
    """限制在项目目录内的已存在文件（HAR 等），非法返回 None。"""
    try:
        f = Path(str(p or "")).resolve()
    except Exception:
        return None
    root = BASE.resolve()
    if f == root or root not in f.parents:
        return None
    return f if f.is_file() else None


def _find_account(accts, plat: str, key):
    return next((x for x in accts if x["plat"] == plat and x["key"] == key), None)


def _new_account(plat: str, name, phone, account_type="normal") -> dict:
    """在界面里新建一份账号配置。

    原先只能手工复制 config*.example.json，而 BASS 的 HAR 导入又要求目标文件
    已存在 —— 全新安装因此在界面里走不通。这里补上入口。
    """
    if plat not in ("qwhdhub", "BASS"):
        return {"ok": False, "err": "请选择平台（全国签到 / 福建活动）"}
    phone = str(phone or "").strip()
    if phone and not re.fullmatch(r"1[3-9]\d{9}", phone):
        return {"ok": False, "err": "手机号应为 11 位数字（1 开头）"}
    name = str(name or "").strip() or (phone[-4:] if phone else "")
    if not name:
        return {"ok": False, "err": "请填手机号（自动用尾号做文件名），或自定义文件名"}
    if not name.endswith(".json"):
        name += ".json"
    # 文件名会拼进路径，必须挡住 ..\ 与绝对路径
    if name.startswith(".") or not re.fullmatch(r"[A-Za-z0-9_\-.]+\.json", name):
        return {"ok": False, "err": "文件名只能用字母、数字、_ - ."}
    sub = "configs" if plat == "qwhdhub" else "configs_fj"
    f = _data_root() / sub / name
    if f.exists():
        return {"ok": False, "err": f"已存在同名配置 {sub}/{name}"}
    if plat == "qwhdhub":
        cfg = load_json(BASE / "config.example.json") or {}
        cfg.update({"app_token": "", "phone": phone})
    else:
        cfg = {"bearer_token": "", "app_id": "0", "prize_prefer": "flow",
               "referer": "https://wap.fj.10086.cn/bass-cultivateGameServer/",
               "phone": phone, "note": "", "bark_url": "", "serverchan_sendkey": ""}
    if account_type not in ("normal", "global"):
        return {"ok": False, "err": "账号类型无效"}
    cfg["account_type"] = account_type
    f.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(f, cfg, indent=2)
    return {"ok": True, "msg": f"已新建 {sub}/{name}，再导入 HAR 填入凭证即可"}


def act_refresh_status() -> dict:
    """逐个账号 dry-run，拉取实时状态刷新仪表盘。"""
    if RUNNER.running:
        return {"ok": False, "err": _busy_err()}
    ok, msg = preflight()
    if not ok:
        return {"ok": False, "err": msg}
    steps = []
    for a in scan_accounts():
        is_qwhd = a["plat"] == "qwhdhub"
        field = "token_qwhd" if is_qwhd else "token_bass"
        skey = stats_key(a["plat"], a["key"])
        if a["token_state"] == "empty":
            RUNNER.push(f"⚠ {a['key']}（{a['plat']}）token 未配置，跳过")
            update_stats(skey, **{field: "empty"})
            continue
        # scan_accounts 的 token_state 只有 empty/filled，过期要看 known_dead
        # （今日死号记录）或 stats 里的 token_qwhd/token_bass。
        if known_dead(_data_root() / a["file"]) or (load_stats().get(skey) or {}).get(field) == "expired":
            # 已过期的号不跑只读检查：必然失败，还会把整批任务标红。
            # 导入新 HAR 后 har_import._mark_verified 会立刻把状态改回 ok，
            # 下次刷新自然就会带上它，不会漏掉恢复的号。
            RUNNER.push(f"⚠ {a['key']}（{a['plat']}）凭证已过期，跳过只读检查（导入新 HAR 后自动恢复）")
            continue
        script = "cmcc_sign.py" if is_qwhd else "cmcc_fj.py"
        parser = (parse_qwhd_output if is_qwhd else parse_bass_output, skey)
        steps.append((py(script, "--config", a["file"], "--dry-run"), parser))
    if not steps:
        RUNNER.push("没有可刷新的账号（token 都为空）")
        return {"ok": False,
                "err": "还没有可刷新的账号：请到「凭证与账号」页点「新建账号」，再导入抓包文件"}
    started = RUNNER.start_sequence("刷新全部账号状态（只读检查）", steps)
    return {"ok": started} if started else {"ok": False, "err": _busy_err()}


# 计划任务的唯一定义处：名字、脚本、触发器类型、注册后的提示语。
# 单个注册与「一键配置全部」都从这里取，两处不会跑偏。
SCHED_DEF = {
    # 只保留 4 个：探测类任务（票据寿命 / JWT 保活）已移除，其余拆开的
    # 任务全部并进 Morning，一张票覆盖签到到秒杀。
    "morning":   ("MobileMorning", "run_morning.bat", "daily",
                  "每天 {t} 运行（签到+消消乐+拓展+豆苗+领券+周三充值日签到+秒杀，一张票跑完）"),
    "daily":     ("MobileDailyReward", "run_daily_reward.bat", "hourly",
                  "每小时一次（长期运行，BASS 三档间隔 60 分钟，必须分开领）"),
    "mail":      ("MobileMailWatch", "run_mail_watch.bat", "10m",
                  "每 10 分钟一次（长期运行，凭证过期时自动收 HAR）"),
    "keepalive": ("MobileAppKeepalive", "run_app_keepalive.bat", "15m",
                  "每 15 分钟一次（App 会话滑动续期，空闲 30 分钟即失效）"),
}
SCHED_TASKS = tuple(v[0] for v in SCHED_DEF.values())

# 推荐方案：一键配置全部时用的时刻。和 README / 文档里的说明保持一致。
# Morning 放在 11:40：11:30~11:40 抓包发邮箱，MailWatch 自动导入，
# 一张票覆盖 签到 → 消消乐 → 拓展 → 豆苗 → 领券 → 秒杀（脚本内部等到 11:59:50）。
# DailyReward 按小时跑（BASS 三档奖励间隔 60 分钟是服务端硬约束；Bearer 实测 ≥20 小时，过期可短信登录双出刷新）。
SCHED_PLAN = [
    ("morning", "11:40"),
    ("daily", "06:00"),
    ("mail", "00:00"),
    ("keepalive", "00:00"),
]

# 每个计划任务的日志文件名（与各 bat 里写的一致）。
# 界面上「失败（见日志）」要能直接点开，不能让用户自己去文件夹翻。
SCHED_LOG = {
    "morning": "morning.log",
    "daily": "daily_reward.log",
    "mail": "mail_watch.log",
    "keepalive": "app_keepalive.log",
}

_NO_PYW_ERR = ("找不到系统 Python（pythonw.exe），无法注册计划任务。\n"
               "请先安装 Python 3.9+ 并勾选 Add Python to PATH，再重开本程序。")

# 计划任务的中文名，提示语里用它而不是 MobileXxx 这种内部代号
SCHED_CN = {
    "morning": "晨间一站式",
    "sign": "每天签到", "daily": "每日奖励", "keepalive": "会话续期",
    "sess": "会话刷新", "seckill": "秒杀抢券", "games": "拓展活动",
    "voucher": "领券中心", "mail": "邮箱收 HAR",
}


# ---------------------------------------------------------------- 版本与更新
#
# 查 GitHub 最新 Release 对比版本。国内访问 api.github.com 常超时/被阻断，
# 所以超时设短、失败一律静默返回 error，前端据此决定是否展示，绝不影响控制台本身。
GITHUB_REPO = "yuriyoung997/cmcc-auto-signin"


def _ver_tuple(s: str) -> tuple:
    """'v1.3' / '1.3.0' / '1.8.0.1' → 四段补零元组，用于比较（支持三段与四段版本）。"""
    parts = tuple(int(x) for x in re.findall(r"\d+", s or "")[:4])
    return parts + (0,) * (4 - len(parts))


def _log_update(msg: str):
    """把每次检查更新记到 gui_data/update_check.log（独立于任务日志，不干扰控制台）。"""
    try:
        path = _data_dir() / "update_check.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(datetime.now().strftime("%Y-%m-%d %H:%M:%S") + "  " + str(msg) + "\n")
    except Exception as e:
        _swallow("update_check.log", e)       # 日志失败绝不影响检测本身


def check_update(timeout: float = 4.0) -> dict:
    """对比当前版本与 GitHub 最新 Release。

    返回 {current, has_update, latest?, url?, name?, published_at?, error?}。
    任何网络/解析异常都收敛成 error 字段，调用方不会拿到异常。
    """
    _log_update(f"检查更新开始（当前 v{VERSION}，超时 {timeout}s）")
    info = {"current": VERSION, "has_update": False}
    api = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    try:
        req = urllib.request.Request(api, headers={
            "User-Agent": f"cmcc-auto-signin/{VERSION}",
            "Accept": "application/vnd.github+json",
        })
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        info["error"] = (str(e) or e.__class__.__name__)[:140]
        _log_update(f"检查更新失败：{info['error']}")
        return info
    latest = str(data.get("tag_name") or "").lstrip("vV")
    if not latest:
        info["error"] = "Release 缺少 tag_name"
        _log_update(f"检查更新失败：{info['error']}")
        return info
    info.update({
        "latest": latest,
        "has_update": _ver_tuple(latest) > _ver_tuple(VERSION),
        "url": data.get("html_url") or "",
        "name": data.get("name") or "",
        "published_at": (data.get("published_at") or "")[:10],
    })
    _log_update(f"检查更新完成：当前 v{VERSION} / 最新 v{latest} → " +
                ("发现新版本" if info["has_update"] else "已是最新"))
    return info


def read_task_log(name: str, tail: int = 200):
    """读某个计划任务日志的尾部若干行；文件名不在白名单内一律拒绝。"""
    if name not in SCHED_LOG.values():
        return None
    try:
        tail = max(1, min(1000, int(tail)))
    except Exception:
        tail = 200
    f = _data_root() / "logs" / name
    if not f.is_file():
        return {"name": name, "lines": [], "missing": True}
    try:
        # 日志可能几十 MB，只 seek 读尾部，别整份进内存
        with open(f, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 256 * 1024))
            text = fh.read().decode("utf-8", errors="replace")
        return {"name": name, "lines": text.splitlines()[-tail:], "size": size}
    except OSError as e:
        return {"name": name, "lines": [], "err": str(e)}


# 重复型任务的 RepetitionDuration 长度。这里踩过一个静默失效的坑：
# 早先写的是「17 小时」和「1 天」，语义是**从注册那一刻起的一个窗口**，
# 窗口一过任务就永久停摆，既不报错也不留痕——
#   11-22 早上就是这样丢了一整天的每日奖励：MobileDailyReward 只在 11-21
#   06:00~23:00 跑过那 17 次，票据探针的样本也正好停在 11-21 23:58。
# 任务计划没有「一直重复」的开关，给 10 年等价于长期有效（到期后重注册即可）。
REPEAT_DAYS = 3650


def _scheduler(python=None):
    if IS_WIN:
        return WindowsScheduler(SCHED_DEF, BASE, python or _pythonw())
    return current_scheduler(SCHED_DEF, BASE, python or _pythonw())


def _sched_start(t: str) -> str:
    return sched_start(t)


def _sched_ps(kind: str, t: str, pyw: str, launcher: str):
    return WindowsScheduler(SCHED_DEF, BASE, pyw).register_script(kind, t, launcher, _sched_start)


def _valid_hhmm(t: str) -> bool:
    return valid_hhmm(t)


def _unix_sched_command(operation, plan=None, python=None):
    py = python or _pythonw() or (sys.executable if getattr(sys, "frozen", False) else "python3")
    if getattr(sys, "frozen", False):
        from common import script_path
        prefix = [sys.executable, "--run-script", str(script_path("run_all.py")), "--scheduler-cli"]
    else:
        from common import script_path
        prefix = [py, str(script_path('run_all.py')), '--scheduler-cli']
    return prefix + [operation, '--base', str(BASE),
            '--python', py, '--plan', json.dumps(plan or [], ensure_ascii=False)]


def _finish_har_import(HI, rep: list, used: int) -> dict:
    for line in rep:
        RUNNER.push("  " + line)
    RUNNER.push("■ HAR 导入结束")
    success, failed = HI.report_outcome(rep)
    if failed or not success:
        HI.notify_import_problem(rep)
    if not success:
        return {"ok": False, "err": "HAR 未导入任何凭证", "report": rep}
    label = "HAR 部分导入成功" if failed else "HAR 导入完成"
    return {"ok": True, "report": rep, "msg": f"{label}（处理 {used} 份）"}


def _import_har_text(har_text: str, key=None) -> dict:
    """解析并导入一份 HAR 原文文本，供 JSON / 二进制流上传共用。"""
    try:
        import har_import as HI
    except Exception as e:
        return {"ok": False, "err": f"har_import 模块不可用：{e}"}
    try:
        rep = HI.apply(har_text, key=(key or None))
        used = 1
    except Exception:
        rep, used = ["✗ HAR 读取或导入失败"], 0
    return _finish_har_import(HI, rep, used)


def _check_bark_url(url: str):
    """校验 Bark 推送地址（允许公网 http/https，阻断内网/元数据地址）。"""
    if not url:
        return None
    try:
        assert_safe_url(url, allow_http=True)
    except ValueError as e:
        return f"Bark 地址不安全或格式错误（{e}）"
    return None


def _push_global(title: str, detail: str, ok_msg: str) -> dict:
    from common import notify as _notify
    ch = load_global_settings()
    bark = str(ch.get("bark_url") or "").strip()
    sc = str(ch.get("serverchan_sendkey") or "").strip()
    pp = str(ch.get("pushplus_token") or "").strip()
    has_channel = any((
        bark, sc, pp,
        os.environ.get("CMCC_BARK_URL", "").strip(),
        os.environ.get("CMCC_SERVERCHAN_SENDKEY", "").strip(),
        os.environ.get("CMCC_PUSHPLUS_TOKEN", "").strip(),
    ))
    if not has_channel:
        return {"ok": False, "err": "没发出去：先在上面填一个推送方式并保存"}
    if _notify(title, detail, bark, sc, pp):
        return {"ok": True, "msg": ok_msg}
    return {"ok": False, "err": "推送发送失败：请检查推送 Token / Bark 地址是否有效"}


def _act_refresh_status(body, accts):
    return act_refresh_status()


def _act_run_all(body, accts):
    import features
    plat = body.get("platform", "all")
    if features.is_wip(plat) and not features.is_enabled(plat):
        return {"ok": False, "err": "该功能开发中，请通过 CMCC_ENABLE_WIP 启用"}
    if plat == "satisfaction":
        return {"ok": False, "err": "该功能尚未接入平台批量运行入口"}
    cmd = py("run_all.py", "--platform", plat)
    if body.get("dry"):
        cmd.append("--dry-run")
    luck = plat == "all" and bool(body.get("luck"))
    # 消消乐跟大转盘不互斥：run_all 里两者本就是独立判断（770-774），
    # 寻宝还会按本轮真做过的事同时上报「参与转盘」「参与消消乐」两个加骰任务。
    xxl = plat == "all" and bool(body.get("xxl"))
    if luck:
        cmd.append("--luck")
    if xxl:
        cmd.append("--xxl")
        times = body.get("xxl_times") or (load_policy().get("xxl") or {}).get("times", 5)
        cmd += ["--xxl-times", str(times)]
    # 拓展活动（游戏中心 / 追剧 / 抽话费）每天都能打卡做任务，抽奖窗口由脚本
    # 自己拦（游戏币周六、追剧周日），非窗口只报余额不消耗。一键理应带上，
    # 否则写好的代码只能等 12:05 定时任务或单独进「拓展活动」页点。
    games = plat == "all" and bool(body.get("games"))
    if games:
        cmd.append("--games")
    # 签到页 AI豆任务跟着一键跑：否则要单独点「签到」才能做
    tasks = plat == "all" and bool(body.get("tasks"))
    if tasks:
        cmd.append("--tasks")
    # AI豆苗养成记默认不进 all，一键按钮显式带上（与 qwhd 共用 app_token）
    doumi = plat == "all" and bool(body.get("doumi"))
    if doumi:
        cmd.append("--doumi")
    if body.get("seckill"):
        cmd.append("--seckill")
        if body.get("seckill_at"):
            cmd += ["--seckill-at", body["seckill_at"]]
    # 环闽寻宝的骰子当天不用就作废，而且寻宝里本身还有「参与消消乐 / 大转盘」
    # 两个加骰子任务，所以只要跑福建这一路就顺带投掉（全国签到不带）。
    xunbao = plat in ("all", "bass") and bool(body.get("xunbao", True))
    if xunbao:
        cmd.append("--xunbao")
        if load_policy().get("xunbao_tasks", True):
            cmd.append("--xunbao-tasks")
        if load_policy().get("xunbao_mutual", True):
            cmd.append("--xunbao-mutual")
    pname = {"all": "全部平台", "qwhd": "全国签到", "bass": "福建活动",
             "qqt": "全球通签到", "coc": "COC 7日打卡", "cut": "福建砍价助力", "none": "不跑签到"}.get(plat, plat)
    title = "签到领福利" if luck else "一键签到"
    label = "%s（%s%s%s%s%s%s%s%s）" % (title, pname, "，只读检查" if body.get("dry") else "",
                              "，含消消乐" if xxl else "",
                              "，含寻宝" if xunbao else "",
                              "，含游戏中心" if games else "",
                              "，含AI豆任务" if tasks else "",
                              "，含AI豆苗" if doumi else "",
                              "，含秒杀" if body.get("seckill") else "")
    result = _start(label, cmd)
    return result


def _act_voucher_run(body, accts):
    dry = bool(body.get("dry"))
    key = body.get("key")
    if key:
        a = _find_account(accts, "qwhdhub", key)
        if not a:
            return {"ok": False, "err": "账号不存在"}
        cmd = py("cmcc_voucher.py", "--config", a["file"])
        if dry:
            cmd.append("--dry-run")
        else:
            cmd.append("--go")
        label = f"领券中心 · {a['key']}"
    else:
        # 全部账号交给 run_all 的 --voucher-only，并行跑、汇总一条
        cmd = py("run_all.py", "--voucher-only")
        if dry:
            cmd.append("--dry-run")
        label = "领券中心（全部账号）"
    return _start(label, cmd)


def _act_qwhd_run(body, accts):
    a = _find_account(accts, "qwhdhub", body.get("key"))
    if not a:
        return {"ok": False, "err": "账号不存在"}
    cmd = py("cmcc_sign.py", "--config", a["file"])
    if body.get("dry"): cmd.append("--dry-run")
    if body.get("claim"): cmd.append("--claim")
    if body.get("tasks"): cmd.append("--tasks")
    if body.get("games"): cmd.append("--games")
    return _start(f"全国签到 · {a['key']}", cmd,
                  parser=(parse_qwhd_output, stats_key("qwhdhub", a["key"])))


def _act_bass_run(body, accts):
    a = _find_account(accts, "BASS", body.get("key"))
    if not a:
        return {"ok": False, "err": "账号不存在"}
    cmd = py("cmcc_fj.py", "--config", a["file"])
    if body.get("only"): cmd.append("--only")
    if body.get("dry"): cmd.append("--dry-run")
    if body.get("claim"): cmd.append("--claim")
    if body.get("roll"): cmd.append("--roll")
    feed = int(body.get("feed") or 0)
    if feed: cmd += ["--feed", str(feed)]
    if body.get("prize"): cmd += ["--prize", str(body["prize"])]
    if body.get("feed_all"): cmd.append("--feed-all")
    if body.get("auto_claim"): cmd.append("--auto-claim")
    # 阶段满时的另一条路：放弃本阶奖品直接升阶（与 --auto-claim 互斥）
    if body.get("continue_stage"): cmd.append("--continue-stage")
    if body.get("tasks"): cmd.append("--tasks")
    if body.get("fb"): cmd.append("--fb-tasks")
    return _start(f"福建活动 · {a['key']}", cmd,
                  parser=(parse_bass_output, stats_key("BASS", a["key"])))


def _act_bass_probe(body, accts):
    a = _find_account(accts, "BASS", body.get("key"))
    if not a:
        return {"ok": False, "err": "账号不存在"}
    return _start(f"福建活动只读探测 · {a['key']}", py("probe_fj.py", "--config", a["file"]))


def _act_luck_run(body, accts):
    cmd = py("cmcc_luck.py")
    if body.get("har"):
        hf = safe_project_path(body["har"])
        if hf is None:
            return {"ok": False, "err": "HAR 路径必须是项目内的文件"}
        cmd += ["--har", str(hf)]
    if body.get("dry"):
        cmd.append("--dry-run")
    if body.get("no_tasks"):
        cmd.append("--no-tasks")
    if body.get("max"):
        cmd += ["--max", str(body["max"])]
    return _start("优惠专区抽奖", cmd,
                  parser=(parse_luck_output, ""))


def _act_xunbao_run(body, accts):
    cmd = py("cmcc_xunbao.py")
    if body.get("key"):
        cmd += ["--key", str(body["key"])]
    if body.get("dry"):
        cmd.append("--dry-run")
    if body.get("tasks"):
        cmd.append("--tasks")
    if body.get("max"):
        cmd += ["--max", str(body["max"])]
    return _start("环闽寻宝记", cmd)


def _act_seckill_run(body, accts):
    f = safe_conf_path(body.get("file"))
    if f is None or not f.is_file():
        return {"ok": False, "err": "配置文件非法或不存在"}
    at = str(body.get("at") or "").strip()
    if at and not re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", at):
        return {"ok": False, "err": "开抢时刻格式应为 HH:MM[:SS]"}
    cmd = py("cmcc_seckill.py", "--config", str(f))
    if body.get("dry"):
        cmd.append("--dry-run")
    elif body.get("once"):
        cmd.append("--once")
    elif at:
        cmd += ["--at", at]
    return _start(f"秒杀抢券 · {f.stem}", cmd,
                  parser=(parse_seckill_output, stats_key("qwhdhub", f.stem)))


def _act_games_run(body, accts):
    f = safe_conf_path(body.get("file"))
    if f is None or not f.is_file():
        return {"ok": False, "err": "配置文件非法或不存在"}
    cmd = py("cmcc_sign.py", "--config", str(f), "--games")
    if body.get("dry"):
        cmd.append("--dry-run")
    elif body.get("tasks"):
        cmd.append("--tasks")
    return _start(f"拓展活动 · {f.stem}", cmd)


def _act_xxl_run(body, accts):
    f = safe_conf_path(body.get("file"))
    if f is None or not f.is_file():
        return {"ok": False, "err": "配置文件非法或不存在"}
    pol = load_policy().get("xxl") or {}
    cmd = py("cmcc_xiaoxiaole.py", "--config", str(f))
    # 「探测关卡」按钮也走只读：脚本的 dry-run 会打印真实关卡，绝不能真开局
    if body.get("dry") or body.get("detect"):
        cmd.append("--dry-run")
    else:
        # 前端现在从「设置 → 自动策略」读参数，传过来的是数字，
        # subprocess 只接受字符串，这里统一转一道，否则会报
        # 「expected str, bytes or os.PathLike object, not int」
        cmd += ["--level", str(body.get("level", pol.get("level", 49))),
                "--star", str(body.get("star", pol.get("star", 3))),
                "--times", str(body.get("times", pol.get("times", 5))),
                "--gap", str(body.get("gap", pol.get("gap", 12)))]
        if pol.get("tasks"):
            cmd.append("--tasks")
    return _start("消消乐", cmd)


def _act_xxl_all(body, accts):
    # 多账号并行：走 run_all 的 ThreadPoolExecutor（每号一个子进程），
    # 顺序是 抽奖 → 消消乐 → 寻宝，所以消消乐做完能顺手把「参与消消乐」
    # 换来的骰子投掉。单号一局、同号不会重复开。
    times = body.get("times") or (load_policy().get("xxl") or {}).get("times", 5)
    cmd = py("run_all.py", "--platform", "none", "--xxl",
             "--xxl-times", str(times), "--xunbao", "--xunbao-tasks")
    if body.get("dry"):
        cmd.append("--dry-run")
    return _start("消消乐（全部账号并行，含寻宝）", cmd)


def _act_har_import(body, accts):
    har = body.get("har")
    if har:
        return _import_har_text(har, key=body.get("key"))
    try:
        import har_import as HI
    except Exception as e:
        return {"ok": False, "err": f"har_import 模块不可用：{e}"}
    try:
        d = body.get("dir") or None
        if d is not None:
            dp = Path(str(d)).resolve()
            root = BASE.resolve()
            if dp != root and root not in dp.parents:
                return {"ok": False, "err": "扫描目录必须在项目内"}
        if body.get("latest"):
            # 只处理最新的一份，避免旧 HAR 里的过期票据覆盖新的
            from common import find_har_files
            cands = find_har_files()
            if not cands:
                return {"ok": False, "err": "没找到 HAR 文件（已查：项目目录 / 下载 / 微信接收目录）"}
            newest = cands[0]
            text = newest.read_text(encoding="utf-8", errors="ignore")
            rep = [f"—— {newest.name}（{newest.stat().st_size // 1048576}MB）——"] + HI.apply(
                text, key=(body.get("key") or None), source_path=newest)
            used = 1
        else:
            rep, used = HI.scan_dir(d)
    except Exception:
        rep, used = ["✗ HAR 读取或导入失败"], 0
    return _finish_har_import(HI, rep, used)


def _act_bass_token_save(body, accts):
    f = safe_conf_path(body.get("file"))
    if f is None or f.parent.name != "configs_fj" or not f.is_file():
        return {"ok": False, "err": "配置文件不存在或不在 configs_fj 下"}
    cfg = load_json(f) or {}
    tok = str(body.get("token", "")).strip()
    if tok.startswith("Bearer "):
        tok = tok[7:].strip()
    cfg["bearer_token"] = tok
    if body.get("phone"):
        cfg["phone"] = str(body["phone"]).strip()
    atomic_write_json(f, cfg, indent=2)
    update_stats(stats_key("BASS", f.stem), token_bass="filled" if tok else "empty")
    return {"ok": True, "msg": f"已保存 {f.name}（token {len(tok)} 字符）"}


def _act_bass_token_new(body, accts):
    return _new_account("BASS", body.get("name", ""), body.get("phone", ""), body.get("account_type", "normal"))


def _act_account_new(body, accts):
    return _new_account(body.get("plat", ""), body.get("name", ""), body.get("phone", ""), body.get("account_type", "normal"))


def _act_account_save(body, accts):
    # 手机号 / 失败推送 / 备注：原先只能手改 JSON，界面上没有入口
    f = safe_conf_path(body.get("file"))
    if f is None or not f.is_file():
        return {"ok": False, "err": "配置文件不存在"}
    cfg = load_json(f) or {}
    phone = str(body.get("phone") or "").strip()
    if phone and not re.fullmatch(r"1[3-9]\d{9}", phone):
        return {"ok": False, "err": "手机号应为 11 位数字（1 开头）"}
    if phone:
        cfg["phone"] = phone
    for field in ("bark_url", "serverchan_sendkey", "pushplus_token"):
        if field not in body:
            continue
        v = str(body.get(field) or "").strip()
        if v and field == "bark_url":
            err = _check_bark_url(v)
            if err:
                return {"ok": False, "err": err}
        if v and field == "serverchan_sendkey" and not re.fullmatch(r"[0-9A-Za-z]+", v):
            return {"ok": False, "err": "SendKey 只能含字母和数字"}
        if v and field == "pushplus_token" and not pushplus_token_ok(v):
            return {"ok": False, "err": "PushPlus Token 格式不对（应为 32 位十六进制）"}
        cfg[field] = v
    if "account_type" in body:
        if body["account_type"] not in ("normal", "global"):
            return {"ok": False, "err": "账号类型无效"}
        cfg["account_type"] = body["account_type"]
    if "note" in body:
        cfg["note"] = str(body.get("note") or "")[:200]
    atomic_write_json(f, cfg, indent=2)
    return {"ok": True, "msg": f"已保存 {f.name}"}


def _act_account_delete(body, accts):
    # 删账号：配置文件 + 死号标记 + 该号 stats + 秒杀会话。
    # 历史台账（awards/luck/xunbao/xxl 等）保留——那是到账记录，
    # 删了会丢账；而且它们不参与账号列表，留着不影响界面。
    f = safe_conf_path(body.get("file"))
    if f is None or not f.is_file():
        return {"ok": False, "err": "配置文件不存在"}
    key = f.stem
    plat = "BASS" if f.parent.name == "configs_fj" else "qwhdhub"

    # 1) 配置文件
    try:
        f.unlink()
    except OSError as e:
        return {"ok": False, "err": f"删除配置文件失败：{e}"}

    # 2) 死号标记（key 口径与 run_all._dead_key 一致）
    try:
        def _drop_dead(d):
            d.pop(f"{f.parent.name}/{f.name}", None)
        update_json(_data_dir() / "dead_tokens.json", _drop_dead, default={})
    except Exception as exc:
        _swallow("account_delete.dead_tokens", exc)

    # 3) stats：平台前缀 + 无前缀两种都清
    try:
        delete_stats(plat, key)
    except Exception as exc:
        _swallow("account_delete.stats", exc)

    # 4) 秒杀会话（按尾号命名）
    try:
        sess = _data_dir() / f"seckill_session_{key}.json"
        if sess.is_file():
            sess.unlink()
    except Exception as exc:
        _swallow("account_delete.seckill_session", exc)

    # 5) 全国签到专属的旁路状态：jwt 缓存 / 「需要新 HAR」名单。
    #    福建（BASS）配置不产生这些文件，且同尾号的全国账号可能还在，只在删全国账号时清。
    if plat == "qwhdhub":
        for extra in (_data_root() / f".cmcc_jwt_cache_{key}.json",):
            try:
                extra.unlink(missing_ok=True)
            except OSError as e:
                _swallow("account_delete.extra", e)
        try:
            def _drop_need(d):
                accs = d.get("accounts")
                if isinstance(accs, list):
                    d["accounts"] = [a for a in accs if not str(a).endswith(key)]
                    if not d["accounts"]:
                        d["needed"] = False
            update_json(_data_dir() / "mail_need.json", _drop_need, default={})
        except Exception as e:
            _swallow("account_delete.mail_need", e)

    # 6) 按账号尾号分键的「当前状态」快照（不是到账台账）：总览/活动页会逐号读它们，
    #    留着已删号会冒出陈旧的提醒（如福袋待领）。福建号 → daily/flowbank，全国号 → luck。
    snap = ("daily_state.json", "flowbank_state.json") if plat == "BASS" else ("luck_state.json",)
    for name in snap:
        try:
            update_json(_data_dir() / name, lambda d: d.pop(key, None), default={})
        except Exception as e:
            _swallow("account_delete.snapshot", e)

    return {"ok": True, "msg": f"已删除账号 {f.name}（历史到账台账保留）"}


def _act_settings_save(body, accts):
    # 「设置一次、长期生效」：推送方式等全局项，存到 gui_data/settings.json
    b = body.get("push") or {}
    bark = str(b.get("bark_url") or "").strip()
    sc = str(b.get("serverchan_sendkey") or "").strip()
    pp = str(b.get("pushplus_token") or "").strip()
    err = _check_bark_url(bark)
    if err:
        return {"ok": False, "err": err}
    if sc and not re.fullmatch(r"[0-9A-Za-z]+", sc):
        return {"ok": False, "err": "SendKey 只能含字母和数字"}
    if pp and not pushplus_token_ok(pp):
        return {"ok": False, "err": "PushPlus Token 格式不对（应为 32 位十六进制）"}
    save_global_settings({
        "bark_url": bark,
        "serverchan_sendkey": sc,
        "pushplus_token": pp,
    })
    return {"ok": True, "msg": "已保存全局设置"}


def _act_mail_save(body, accts):
    # Gmail 收 HAR：授权码单独存 gui_data/mail_settings.json，不进 git
    m = body.get("mail") or {}
    old = _load_json_safe(_data_dir() / "mail_settings.json") or {}
    pwd = str(m.get("password") or "").strip()
    cfg = {
        "enabled": bool(m.get("enabled", old.get("enabled", False))),
        "provider": str(m.get("provider") or "qq").strip().lower(),
        "host": str(m.get("host") or "imap.qq.com").strip(),
        "port": int(m.get("port") or 993),
        "user": str(m.get("user") or "").strip(),
        "password": pwd or str(old.get("password") or ""),
        "sender": str(m.get("sender") or "").strip(),
        "subject_keyword": str(m.get("subject_keyword") or "HAR").strip(),
    }
    if cfg["enabled"] and (not cfg["user"] or not cfg["password"]):
        return {"ok": False, "err": "启用收件前要填邮箱地址和应用专用密码"}
    atomic_write_json(_data_dir() / "mail_settings.json", cfg, indent=1)
    return {"ok": True, "msg": "邮箱收件设置已保存"}


def _act_mail_test(body, accts):
    # 不能在冻结版里再拉一个 exe 子进程：onefile 解压一次就要几十秒，
    # 60 秒超时会误报「测试失败」。直接在当前进程加载模块测连通。
    try:
        spec = importlib.util.spec_from_file_location("mail_watch", BASE / "mail_watch.py")
        mw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mw)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = mw.test_connection(mw.conf())
        text = buf.getvalue().strip()[-600:]
        return ({"ok": rc == 0, "msg": text} if rc == 0
                else {"ok": False, "err": text})
    except Exception as e:
        return {"ok": False, "err": f"测试失败：{e}"}


def _act_notify_report(body, accts):
    # 推送「今日战报」：当天到手的东西按账号分组，带流量/话费合计
    from common import daily_report as _report
    title, body_txt = _report()
    return _push_global(title, body_txt, "已推送今日战报，看看手机有没有收到")


def _act_notify_test(body, accts):
    # 发一条测试推送，验证通道是否通
    return _push_global(
        "中国移动签到 · 测试推送",
        "这是一条测试消息。收到即说明推送通道正常。",
        "已发送测试推送，看看手机有没有收到",
    )


def _act_policy_save(body, accts):
    # 「设置一次、长期生效」：喂养/领奖策略存盘，定时任务每轮读它执行
    b = body.get("bass") or {}
    try:
        feed = int(b.get("feed") or 0)
        hour = int(b.get("feed_hour") if b.get("feed_hour") is not None else 12)
    except Exception:
        return {"ok": False, "err": "喂养轮数/小时必须是数字"}
    if not 0 <= feed <= 50:
        return {"ok": False, "err": "喂养轮数应在 0~50（每轮 250 饲料）"}
    if not 0 <= hour <= 23:
        return {"ok": False, "err": "喂养小时应在 0~23"}
    full = str(b.get("on_stage_full") or "stop")
    if full not in ("stop", "claim", "continue"):
        return {"ok": False, "err": "阶段满处理只能是 stop / claim / continue"}
    prize = str(b.get("prize") or "fee")
    if prize not in ("fee", "flow", "discount"):
        return {"ok": False, "err": "奖品档位只能是 fee / flow / discount"}
    patch = {"bass": {
        "feed": feed, "feed_hour": hour, "on_stage_full": full, "prize": prize,
        "feed_all": bool(b.get("feed_all")),
        "tasks": bool(b.get("tasks")), "fb_tasks": bool(b.get("fb_tasks")),
    }}
    # 转盘免费次数当天清零，默认开；界面勾掉才不自动抽
    patch["luck"] = bool(body.get("luck", True))
    # 抽之前顺手把「加抽奖次数」的任务做掉（4 个任务 ≈ 2 次机会）
    patch["luck_tasks"] = bool(body.get("luck_tasks", True))
    # 寻宝骰子同样当天作废；任务上报只涉及「参与天天大转盘」这类真做过的
    old_pol = load_policy()
    patch["xunbao"] = bool(body.get("xunbao", True))
    patch["coupon_world"] = bool(body.get("coupon_world", True))
    patch["xunbao_tasks"] = bool(body.get("xunbao_tasks", old_pol.get("xunbao_tasks", True)))
    patch["xunbao_mutual"] = bool(body.get("xunbao_mutual", old_pol.get("xunbao_mutual", True)))
    xxl = body.get("xxl")
    if isinstance(xxl, dict):
        try:
            star_raw = xxl.get("star")
            star_val = 3 if star_raw is None or str(star_raw).strip() == "" else int(star_raw)
            patch["xxl"] = {
                "level": max(1, int(xxl.get("level") or 49)),
                "star": min(3, max(0, star_val)),
                "times": min(20, max(1, int(xxl.get("times") or 5))),
                "gap": min(120, max(5, int(xxl.get("gap") or 12))),
                # 做金币任务 → 200 金币换 1 点体力，避免卡在「没体力」不动关卡
                "tasks": bool(xxl.get("tasks", True)),
            }
        except Exception:
            return {"ok": False, "err": "消消乐参数必须是数字"}
    sk = body.get("seckill")
    if isinstance(sk, dict):
        at = str(sk.get("at") or "").strip()
        if at and not re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", at):
            return {"ok": False, "err": "开抢时刻格式应为 HH:MM[:SS]"}
        patch["seckill"] = {"at": at}
    merged = save_policy(patch)
    return {"ok": True, "policy": merged,
            "msg": "策略已保存，定时任务下一轮就按这个执行"}


def _act_sched_query(body, accts):
    cmd = (WindowsScheduler.command(_scheduler().query_script()) if IS_WIN
           else _unix_sched_command("query"))
    return _start("查询计划任务", cmd, need_py=False)


def _act_sched_reg(body, accts):
    # 隐藏启动：无窗口 pythonw + run_hidden.py，避免任务跑起来时闪黑窗口
    pyw = _pythonw()
    if not pyw:
        if IS_WIN:
            return {"ok": False, "err": _NO_PYW_ERR}
        pyw = sys.executable if getattr(sys, "frozen", False) else "python3"
    launcher = str(BASE / "run_hidden.py")
    kind = body.get("kind", "sign")
    t = str(body.get("time") or "11:45").strip()
    # t 会插进单引号 PowerShell 字符串，不校验就能闭合引号注入任意命令
    if not _valid_hhmm(t):
        return {"ok": False, "err": "时间格式应为 HH:MM（00:00~23:59）"}
    if kind not in SCHED_DEF:
        return {"ok": False, "err": "未知任务类型"}
    if IS_WIN:
        name, ps = _sched_ps(kind, t, pyw, launcher)
        cmd = WindowsScheduler.command(ps)
    else:
        name = SCHED_DEF[kind][0]
        cmd = _unix_sched_command("register", [[kind, t]], pyw)
    return _start(f"注册计划任务 {name}", cmd, need_py=False)


def _act_sched_apply_all(body, accts):
    # 一次调用注册全部任务：8 个 Register-ScheduledTask 塞进同一个 PowerShell 会话，
    # 比在界面上点多次快，也不用逐个等状态刷新。
    pyw = _pythonw()
    if not pyw:
        if IS_WIN:
            return {"ok": False, "err": _NO_PYW_ERR}
        pyw = sys.executable if getattr(sys, "frozen", False) else "python3"
    launcher = str(BASE / "run_hidden.py")
    plan = body.get("plan") or [[k, t] for k, t in SCHED_PLAN]
    if not isinstance(plan, list) or not plan:
        return {"ok": False, "err": "方案为空"}
    parts, names = [], []
    for item in plan:
        try:
            kind, t = item[0], str(item[1])
        except Exception:
            return {"ok": False, "err": "方案格式应为 [[类型, 时刻], ...]"}
        if kind not in SCHED_DEF:
            return {"ok": False, "err": f"未知任务类型 {kind}"}
        if not _valid_hhmm(t):
            return {"ok": False, "err": f"{kind} 的时刻格式应为 HH:MM（00:00~23:59）"}
        if IS_WIN:
            name, ps = _sched_ps(kind, t, pyw, launcher)
            parts.append(ps)
        else:
            name = SCHED_DEF[kind][0]
            parts.append([kind, t])
        names.append(f"{SCHED_CN.get(kind, name)} {t}")
    with _SCHED_LOCK:
        _SCHED_CACHE["at"] = 0.0
        _SCHED_CACHE["floor"] = _SCHED_CACHE["seq"]
    cmd = (WindowsScheduler.command("\n".join(parts)) if IS_WIN
           else _unix_sched_command("register", parts, pyw))
    r = _start("一键配置全部计划任务", cmd, need_py=False)
    if r.get("ok"):
        r["msg"] = f"正在配置 {len(parts)} 个任务：{'、'.join(names)}"
    return r


def _act_sched_unreg_all(body, accts):
    cmd = (WindowsScheduler.command(_scheduler().unregister_all_script()) if IS_WIN
           else _unix_sched_command("unregister_all"))
    with _SCHED_LOCK:
        _SCHED_CACHE["at"] = 0.0
        _SCHED_CACHE["floor"] = _SCHED_CACHE["seq"]
    return _start("注销全部计划任务", cmd, need_py=False)


def _act_sched_refresh(body, accts):
    # 清缓存后同步重读一次，直接把结果回给前端（注册/注销是异步跑的，
    # 前端等两秒再调这个，就能立刻看到新状态）
    with _SCHED_LOCK:
        _SCHED_CACHE["at"] = 0.0
        _SCHED_CACHE["floor"] = _SCHED_CACHE["seq"]
    return {"ok": True, "sched": _sched_state(ttl=0.0)}


def _act_sched_unreg(body, accts):
    name = body.get("name", "")
    if name not in SCHED_TASKS:
        return {"ok": False, "err": "非法任务名"}
    kind = next(k for k, v in SCHED_DEF.items() if v[0] == name)
    cmd = (WindowsScheduler.command(_scheduler().unregister_script(kind)) if IS_WIN
           else _unix_sched_command("unregister", [kind]))
    return _start(f"注销计划任务 {name}", cmd, need_py=False)


def _act_stop(body, accts):
    label = RUNNER.request_stop()
    if label is None:
        return {"ok": True, "msg": "当前没有正在运行的任务"}
    return {"ok": True, "msg": f"已请求停止「{label}」"}


# ======================================================================
# 短信验证码登录（cmcc_sms_login 的控制台入口）
# ======================================================================
#
# 前端只传「configs 下的配置文件名」，这里负责：
#   · 把配置名限制成已存在的 configs/<basename>.json（不接受任何路径分隔符，防目录穿越）；
#   · 发验证码加内存冷却（防刷，只在内存里，不写盘）；
#   · 登录成功后**先**趁新鲜窗口换福建 BASS，再写全国 app_token —— 顺序反了就错过窗口；
#   · 任何返回文案都不带 app_token / bearer / 验证码，验证码也不写日志、不落盘。

SMS_SEND_COOLDOWN_SECONDS = 60.0
_SMS_SEND_LOCK = threading.Lock()
_SMS_SEND_LAST = {}          # 配置名 -> 上次发起发送的时刻（内存，重启即清）


def _sms_now() -> float:
    """冷却计时用的时钟（单独包一层，测试可直接替换）。"""
    return time.monotonic()


def _sms_config_path(name):
    """把前端传来的配置名限制成已存在的 configs/<basename>.json，非法返回 None。

    只认纯文件名：不接受路径分隔符（../、configs/xxx）、不接受隐藏文件、
    不接受非 .json；拼完还要确认落点仍在 configs 目录内。
    """
    raw = str(name or "").strip()
    if not raw or "/" in raw or "\\" in raw:
        return None
    if raw.startswith(".") or not re.fullmatch(r"[A-Za-z0-9_\-.]+\.json", raw):
        return None
    root = (_data_root() / "configs").resolve()
    f = (root / raw).resolve()
    if root not in f.parents:
        return None
    return f if f.is_file() else None


def _sms_load_account(name):
    """读 configs 下的账号配置并做基本校验。

    返回 (路径, 配置, 手机号, 错误文案)；成功时错误文案为空串。
    """
    path = _sms_config_path(name)
    if path is None:
        return None, None, "", "配置文件不存在或不在 configs 下（只接受 configs 下的文件名）"
    cfg = load_json(path)
    if not isinstance(cfg, dict):
        return None, None, "", f"{path.name} 不是有效的 JSON 配置"
    phone = str(cfg.get("phone") or "").strip()
    if not re.fullmatch(r"1\d{10}", phone):
        return None, None, "", f"{path.name} 缺少手机号（短信登录只刷新已有账号）"
    if not str(cfg.get("xk") or "").strip():
        return None, None, "", f"{path.name} 缺少 xk（请先用 HAR 导入一次设备）"
    if not isinstance(cfg.get("device"), dict) or not cfg.get("device"):
        return None, None, "", f"{path.name} 缺少设备指纹（请先用 HAR 导入）"
    return path, cfg, phone, ""


def _sms_module():
    """按需导入短信登录模块（缺依赖时要能说清，不让 500 崩掉整个动作）。"""
    import cmcc_sms_login
    return cmcc_sms_login


def _sms_redact(text, secrets) -> str:
    """把文案里可能回显的票据 / 验证码换成 ***。"""
    out = str(text or "")
    for s in secrets:
        if s:
            out = out.replace(str(s), "***")
    return out


def _sms_clear_dead(rel_file: str):
    """清掉该配置的死票标记（key 口径与 run_all._dead_key 一致）。

    写入失败只留痕：这一步是「锦上添花」，不能把已经成功的登录报成失败。
    """
    try:
        def _drop(d):
            d.pop(rel_file, None)
        update_json(_data_dir() / "dead_tokens.json", _drop, default={})
    except Exception as exc:
        _swallow("sms_login.dead_tokens", exc)


def _sms_mark_token_ok(plat: str, key: str, field: str):
    """把该号票据状态标回 ok（口径与 har_import._mark_verified 一致）。"""
    stamp = datetime.now().strftime("%m-%d %H:%M")
    try:
        update_stats(stats_key(plat, key), **{field: "ok", field + "_at": stamp})
    except Exception as exc:
        _swallow("sms_login.stats", exc)


def _act_sms_send(body, accts):
    """下发短信验证码：{action:"sms_send", config:"3239.json"}。"""
    path, cfg, phone, err = _sms_load_account(body.get("config"))
    if err:
        return {"ok": False, "err": err}
    name = path.name
    now = _sms_now()
    with _SMS_SEND_LOCK:
        last = _SMS_SEND_LAST.get(name)
        if last is not None and now - last < SMS_SEND_COOLDOWN_SECONDS:
            wait = int(SMS_SEND_COOLDOWN_SECONDS - (now - last)) + 1
            return {"ok": False, "err": f"短信发送太频繁，请约 {wait} 秒后再试"}
        _SMS_SEND_LAST[name] = now
    try:
        S = _sms_module()
    except Exception as exc:
        return {"ok": False, "err": f"短信登录模块不可用：{type(exc).__name__}"}
    try:
        res = S.send_sms_code(cfg, phone)
    except Exception as exc:
        return {"ok": False, "err": f"发送验证码失败：{type(exc).__name__}"}
    res = res if isinstance(res, dict) else {}
    if not res.get("ok"):
        return {"ok": False, "err": "发送验证码失败：" + (str(res.get("msg") or "") or "接口未返回原因"),
                "status": res.get("status", 0)}
    return {"ok": True, "msg": "验证码已发送，请查收短信（验证码不要发给任何人）",
            "status": res.get("status", 200)}


def _sms_kicked_peers(accts, phone: str) -> list[str]:
    """同一设备组（device_group）里的其他手机号（用于短信登录后「对方待复验」提示）。"""
    target_groups = {str(a.get("device_group") or "") for a in (accts or [])
                     if str(a.get("phone") or "") == phone} - {""}
    if not target_groups:
        return []
    return sorted({str(a.get("phone") or "") for a in (accts or [])
                   if str(a.get("phone") or "")
                   and str(a.get("phone")) != phone
                   and str(a.get("device_group") or "") in target_groups})


def _act_sms_login(body, accts):
    """短信验证码登录：{action:"sms_login", config:"3239.json", code:"123456"}。

    成功标准只有一个：新的全国 app_token 写进了配置（save_app_token 内部会先
    refreshSession 实测）。福建 BASS 是加分项，换不到 / 写不进都不影响成功。

    返回带结构化状态：app_ok / bass_ok / partial（全国成功但 BASS 失败）/
    kicked（同设备组其他号，前端可标「待复验」）；文案仍不泄露任何票据。
    """
    path, cfg, phone, err = _sms_load_account(body.get("config"))
    if err:
        return {"ok": False, "err": err, "app_ok": False}
    code = str(body.get("code") or "").strip()
    if not re.fullmatch(r"\d{4,8}", code):
        return {"ok": False, "err": "验证码应为 4~8 位数字"}
    try:
        S = _sms_module()
    except Exception as exc:
        return {"ok": False, "err": f"短信登录模块不可用：{type(exc).__name__}"}
    secrets = (code,)

    try:
        login = S.sms_login(cfg, phone, code)
    except Exception as exc:
        return {"ok": False, "err": f"登录失败：{type(exc).__name__}"}
    login = login if isinstance(login, dict) else {}
    token = str(login.get("app_token") or "")
    if not login.get("ok") or not token:
        return {"ok": False, "err": "登录失败：" + (_sms_redact(login.get("msg"), secrets)
                                            or "接口未返回原因")}
    secrets = (code, token)

    # a) 先趁新鲜窗口换福建 BASS，再写盘 —— 顺序反了就可能错过窗口
    try:
        bass = S.fetch_bass_bearer(cfg, phone, token)
        bass = bass if isinstance(bass, dict) else {}
    except Exception as exc:
        bass = {"ok": False, "msg": type(exc).__name__}

    # b) 全国 app_token：save_app_token 内部 refreshSession 实测 + 备份 + 原子写
    try:
        saved = S.save_app_token(path, token, phone)
    except Exception as exc:
        return {"ok": False, "err": f"新票据保存失败（{type(exc).__name__}），配置未改动"}
    saved = saved if isinstance(saved, dict) else {}
    if not saved.get("ok"):
        return {"ok": False, "err": "新票据未通过校验，配置未改动："
                + _sms_redact(saved.get("msg"), secrets)}

    notes = ["已更新全国票据"]
    bass_ok = False
    fj = _data_root() / "configs_fj" / path.name
    fj_cfg = load_json(fj) if fj.is_file() else None
    fj_ok = isinstance(fj_cfg, dict) and str(fj_cfg.get("phone") or "") == phone
    # c) 福建 BASS：同名配置存在且手机号对得上才写
    if bass.get("ok"):
        bearer = str(bass.get("bearer_token") or "")
        secrets = secrets + (bearer,)
        if bearer and fj_ok:
            try:
                saved2 = S.save_bass_bearer(fj, bearer, phone, verify=True)
            except Exception as exc:
                saved2 = {"ok": False, "msg": type(exc).__name__}
            saved2 = saved2 if isinstance(saved2, dict) else {}
            if saved2.get("ok"):
                bass_ok = True
                notes.append("已同步福建 BASS")
                _sms_clear_dead("configs_fj/" + fj.name)
                _sms_mark_token_ok("BASS", fj.stem, "token_bass")
            else:
                notes.append("福建 BASS 未写入（" + _sms_redact(saved2.get("msg"), secrets)
                             + "），需重新登录福建")
        else:
            notes.append("未找到手机号匹配的福建配置，BASS 未写入")
    else:
        notes.append("福建 BASS 换取失败（" + _sms_redact(bass.get("msg"), secrets)
                     + "），需重新登录；全国票据已可用")

    # d) 死票标记 + stats 状态：全国这边已经实测通过，可以标回 ok
    _sms_clear_dead("configs/" + path.name)
    _sms_mark_token_ok("qwhdhub", path.stem, "token_qwhd")
    return {"ok": True, "msg": "；".join(notes), "app_ok": True,
            "bass_ok": bass_ok, "partial": bool(fj_ok and not bass_ok),
            "kicked": _sms_kicked_peers(accts, phone)}


_ACTIONS = {
    "refresh_status": _act_refresh_status,
    "run_all": _act_run_all,
    "voucher_run": _act_voucher_run,
    "qwhd_run": _act_qwhd_run,
    "bass_run": _act_bass_run,
    "bass_probe": _act_bass_probe,
    "luck_run": _act_luck_run,
    "xunbao_run": _act_xunbao_run,
    "seckill_run": _act_seckill_run,
    "games_run": _act_games_run,
    "xxl_run": _act_xxl_run,
    "xxl_all": _act_xxl_all,
    "har_import": _act_har_import,
    "bass_token_save": _act_bass_token_save,
    "bass_token_new": _act_bass_token_new,
    "account_new": _act_account_new,
    "account_save": _act_account_save,
    "account_delete": _act_account_delete,
    "settings_save": _act_settings_save,
    "mail_save": _act_mail_save,
    "mail_test": _act_mail_test,
    "notify_report": _act_notify_report,
    "notify_test": _act_notify_test,
    "policy_save": _act_policy_save,
    "sched_query": _act_sched_query,
    "sched_reg": _act_sched_reg,
    "sched_apply_all": _act_sched_apply_all,
    "sched_unreg_all": _act_sched_unreg_all,
    "sched_refresh": _act_sched_refresh,
    "sched_unreg": _act_sched_unreg,
    "sms_send": _act_sms_send,
    "sms_login": _act_sms_login,
    "stop": _act_stop,
}


def do_action(body: dict):
    act = body.get("action", "")
    fn = _ACTIONS.get(act) if isinstance(act, str) else None
    if fn is None:
        return {"ok": False, "err": f"未知动作 {act}"}
    accts = scan_accounts()
    try:
        return fn(body, accts)
    finally:
        _invalidate_read_cache()     # 动作可能写了策略/设置/邮件配置：保存后立即读到新值


# ======================================================================
# HTTP 服务
# ======================================================================

def _month_sums(s: dict) -> dict:
    """按 history 统计「本月」领取量与任务数。

    界面原来只显示累计——数字只增不减，看着没意义（一天 1GB 和一天 0 都只是「更多」）。
    月度量从 history 现算，不动历史数据结构，老数据也立刻可用；
    history 保留 45 条，保证一整月都算得全。
    """
    prefix = TODAY()[:7]
    flow = 0.0
    tasks = 0
    feeds = 0
    for h in (s.get("history") or []):
        if str(h.get("date") or "").startswith(prefix):
            flow += h.get("flow_mb") or 0
            tasks += h.get("tasks") or 0
            feeds += h.get("feeds") or 0
    return {"flow_mb_month": round(flow, 1), "tasks_month": tasks, "feeds_month": feeds}


def _stats_for(st: dict, plat: str, key: str, shared_keys: set) -> dict:
    """按平台读取某账号的统计条目，并兼容旧版无前缀条目。"""
    skey = stats_key(plat, key)
    if isinstance(st.get(skey), dict):
        return st[skey]
    legacy = st.get(key)
    if not isinstance(legacy, dict):
        return {}
    own = PLAT_STATS_FIELDS.get(plat, frozenset())
    other = PLAT_STATS_FIELDS.get("BASS" if plat == "qwhdhub" else "qwhdhub", frozenset())
    has_own = any(k in legacy for k in own)
    has_other = any(k in legacy for k in other)
    if (key not in shared_keys and not has_other) or (has_own and not has_other):
        return legacy
    out = {k: v for k, v in legacy.items() if k in own}
    out.update(_month_sums(out))
    return out


def build_state():
    import features
    # 共享缓存对象 + 逐条浅拷：下面 v.update(...) 只改拷贝，history 等嵌套只读
    st = {k: (dict(v) if isinstance(v, dict) else v)
          for k, v in _cached_json(_data_dir() / "stats.json", {}, copy=False).items()}
    accts = scan_accounts()
    env_ok, env_msg = preflight()
    for k, v in st.items():
        if isinstance(v, dict):
            v.update(_month_sums(v))
    key_counts = {}
    for a in accts:
        key_counts[a["key"]] = key_counts.get(a["key"], 0) + 1
    shared_keys = {k for k, n in key_counts.items() if n > 1}
    # 按手机号分组
    phones = {}
    enriched = []
    for a in accts:
        p = a["phone"] or a["key"]
        g = phones.setdefault(p, {"phone": p, "plats": {}})
        s = _stats_for(st, a["plat"], a["key"], shared_keys)
        item = {**a, "stats_key": stats_key(a["plat"], a["key"]), "stats": s}
        enriched.append(item)
        g["plats"][a["plat"]] = item
    mail = _cached_json(_data_dir() / "mail_settings.json", {}, copy=False) or {}   # 只读一次
    return {
        "wip_features": [{"id": key, **features.WIP_FEATURES[key], "enabled": features.is_enabled(key)} for key in ("coclucky", "cut", "fjclock", "coc", "qqt", "satisfaction")],
        "version": VERSION,
        "accounts": list(phones.values()),
        "raw_accounts": enriched,
        "stats": st,
        "eff": efficiency(),
        "task": {"running": RUNNER.running, "label": RUNNER.label},
        "bass_files": [str(f.relative_to(_data_root())) for f in account_configs(_data_root() / "configs_fj")] if (_data_root() / "configs_fj").exists() else [],
        # 以下 copy=False：随即序列化，只读
        "flowbank": _cached_json(_data_dir() / "flowbank_state.json", {}, copy=False),
        "daily": _cached_json(_data_dir() / "daily_state.json", {}, copy=False),
        "luck": _cached_json(_data_dir() / "luck_state.json", {}, copy=False),
        "xunbao": _cached_json(_data_dir() / "xunbao_state.json", {}, copy=False),
        "xxl": _cached_json(_data_dir() / "xxl_state.json", {}, copy=False),
        "awards": _awards_view(),
        "v3": _v3_view(enriched, phones),
        "seckill_sessions": _list_seckill_sessions(),
        "sched": _sched_state(),
        "sched_read_ok": _SCHED_CACHE["ok"],
        "sched_logs": SCHED_LOG,
        "sched_cn": SCHED_CN,
        "env": {"ok": env_ok, "msg": env_msg},
        "policy": _cached_policy(copy=False),
        "settings": _cached_settings(copy=False),
        "mail": {**mail, "password": "******" if mail.get("password") else ""},
        # 最近被吞掉的异常：排障时先看这里，就知道「是哪一处静默失败」
        "diagnostics": {"swallowed": swallowed_diagnostics()},
    }


# 到账流水的「来源」属于哪张卡。全国签到那边只有签到奖品和签到有礼的每周秒杀，
# 其余（养成、转盘、消消乐、寻宝）都走福建 bass 鉴权。认不出的新来源归福建，
# 因为新加的活动脚本基本都是福建那套。
QWHD_SOURCES = ("每日签到", "累计签到", "每周秒杀", "游戏币", "追剧领福利", "次数", "掼蛋次数",
                "2026年度通信人设")


def award_platform(source) -> str:
    src = str(source or "")
    return "qwhdhub" if any(src.startswith(x) for x in QWHD_SOURCES) else "BASS"


def _common_for_awards():
    """取「口径函数」所在的 common 模块。

    历史上这里干过一件脏活：打包后 `common.py` 是打包当天冻进 exe 的，
    所以额外按文件路径再加载一份"磁盘版"给台账用。代价是内存里同时存在两份
    common，其它函数（is_token_dead / save_policy …）仍用冻结版，规则只改了一半。

    现在由 disk_imports 在启动时统一接管：`import common` 拿到的就是磁盘那份，
    这个函数因此退化成「直接返回同一个模块」，只为兼容旧调用点保留。
    """
    import common as mod
    return mod


def _awards_view(limit=40) -> dict:
    """到账台账：只挑「到手可用」的，按天/按号汇总给前端。

    用户的原话是「别让我看喂了几次，就告诉我今天到手多少流量」，
    所以这里的口径是**实际到手的流量 + 无门槛可直接兑换的话费券**。
    有门槛的券（充值/满减/手气红包）只计数、不进列表、不计入张数。
    """
    try:
        C = _common_for_awards()
    except Exception:
        return {"recent": [], "recent_total": 0, "recent_limit": limit,
                "today": {}, "month": {}, "by_account": {}}

    today = TODAY()
    month = today[:7]
    # 只缓存「读文件 + 按当前规则重判」这层；today/month 汇总每次现算，跨天自然更新
    recs = _cached_value(C.AWARDS_FILE, C.load_awards, copy=False)   # 新的在前；本函数只读
    recent = []
    recent_total = 0
    for r in recs:
        if r.get("ignored"):
            continue                 # 话费型手气红包：用户要求直接不显示
        if r.get("need_recharge"):
            continue                 # 要充值 / 要花钱买的券不上榜
        if r.get("kind") not in ("flow", "fee"):
            # 打车券、AI豆兑换券这类既不折流量也不抵话费，列出来两栏全是「—」，
            # 用户要的是「今天到手多少流量、几张话费券」，所以不进明细。
            continue
        recent_total += 1
        if len(recent) < limit:
            recent.append(r)

    def agg(prefix):
        flow, fee, recharge, yuan, th_yuan = 0.0, 0, 0, 0.0, 0.0
        for r in recs:
            if not str(r.get("at", "")).startswith(prefix):
                continue
            if r.get("ignored"):
                continue             # 话费型手气红包：不计入任何数字
            amt = float(r.get("yuan") or 0)
            if r.get("need_recharge"):
                recharge += 1
                th_yuan += amt
                continue
            if r.get("kind") == "flow":
                flow += float(r.get("size_mb") or 0)
            elif r.get("kind") == "fee":
                fee += 1
                yuan += amt
        return {"flow_mb": round(flow, 1), "fee_count": fee, "fee_yuan": round(yuan, 2),
                "recharge_count": recharge, "recharge_yuan": round(th_yuan, 2)}

    by = {}
    by_day = {}
    # 同一号码有「全国签到」「福建活动」两张卡，按来源拆开记，
    # 不然两张卡显示同一个数字，看着像拿了两份。
    by_plat = {}          # 尾号 → {qwhdhub|BASS: {flow_mb, fee_count, fee_yuan}}
    by_day_plat = {}      # 尾号 → {qwhdhub|BASS: {日期: MB}}
    fee_day_plat = {}     # 尾号 → {qwhdhub|BASS: {日期: 话费券面额}}（给卡片 7 天图用）
    fee_day = {}          # 日期 → 当天拿到的无门槛话费券张数（给「本月已得话费」画迷你趋势）
    for r in recs:
        if (not str(r.get("at", "")).startswith(month)
                or r.get("need_recharge") or r.get("ignored")):
            continue
        tail = str(r.get("account") or "")[-4:] or "?"
        plat = award_platform(r.get("source"))
        b = by.setdefault(tail, {"flow_mb": 0.0, "fee_count": 0, "fee_yuan": 0.0, "last": ""})
        bp = by_plat.setdefault(tail, {}).setdefault(
            plat, {"flow_mb": 0.0, "fee_count": 0, "fee_yuan": 0.0})
        if r.get("kind") == "flow":
            mb = float(r.get("size_mb") or 0)
            b["flow_mb"] = round(b["flow_mb"] + mb, 1)
            bp["flow_mb"] = round(bp["flow_mb"] + mb, 1)
            d = str(r.get("at", ""))[:10]
            dd = by_day.setdefault(tail, {})
            dd[d] = round(dd.get(d, 0) + mb, 1)
            dp = by_day_plat.setdefault(tail, {}).setdefault(plat, {})
            dp[d] = round(dp.get(d, 0) + mb, 1)
        elif r.get("kind") == "fee":
            yuan = float(r.get("yuan") or 0)
            b["fee_count"] += 1
            b["fee_yuan"] = round(b["fee_yuan"] + yuan, 2)
            bp["fee_count"] += 1
            bp["fee_yuan"] = round(bp["fee_yuan"] + yuan, 2)
            d = str(r.get("at", ""))[:10]
            fee_day[d] = fee_day.get(d, 0) + 1
            dp = fee_day_plat.setdefault(tail, {}).setdefault(plat, {})
            dp[d] = round(dp.get(d, 0) + yuan, 2)
        if not b["last"]:
            b["last"] = r.get("name") or ""

    usable_fee = [r for r in recs
                  if r.get("kind") == "fee" and not r.get("need_recharge")
                  and not r.get("ignored")]
    return {"recent": recent, "recent_total": recent_total, "recent_limit": limit,
            "today": agg(today), "month": agg(month),
            "by_account": by, "by_day": by_day, "fee_day": fee_day,
            "by_plat": by_plat, "by_day_plat": by_day_plat,
            "fee_day_plat": fee_day_plat,
            # 历史累计：话费券张数 + 合计面额（只算无门槛可直接兑换的）
            "fee_total": len(usable_fee),
            "fee_yuan_total": round(sum(float(r.get("yuan") or 0) for r in usable_fee), 2),
            # 本月有门槛的券明细（只有名字）：列表里不出现，但要让用户知道「哪张券不算」
            # 话费型手气红包（ignored）连这里也不出现——用户要求直接不显示
            "month_threshold": [{"name": r.get("name") or "", "at": r.get("at") or "",
                                 "yuan": float(r.get("yuan") or 0)}
                                for r in recs
                                if str(r.get("at", "")).startswith(month)
                                and r.get("need_recharge") and not r.get("ignored")]}


def _v3_empty_metrics() -> dict:
    return {"flow_mb": 0.0, "month_pkg_mb": 0.0, "pack_mb": 0.0, "day_mb": 0.0,
            "fee_count": 0, "fee_yuan": 0.0,
            "fee_big_count": 0, "fee_big_yuan": 0.0,
            "fee_small_count": 0, "fee_small_yuan": 0.0}


def _v3_bucket(r: dict) -> str:
    """流量分桶：月包 / 券包（未标周期的券包、到店券、手气红包）/ 日包；话费回 fee。

    与 2026-12 真实 awards.json 的 3+1 口径对齐：
      月包 45.84GB / 券包 96.00GB / 日包 107.43GB / 话费 55 张 ¥12.79。
    """
    if r.get("kind") == "fee":
        return "fee"
    name = str(r.get("name") or "")
    if "月包" in name:
        return "month"
    if "日包" in name:
        return "day"
    return "pack"


def _v3_add_metric(acc: dict, rec: dict, bucket: str) -> None:
    if rec.get("kind") == "flow":
        mb = float(rec.get("mb") or 0)
        acc["flow_mb"] += mb
        key = {"month": "month_pkg_mb", "pack": "pack_mb", "day": "day_mb"}[bucket]
        acc[key] += mb
    else:
        yuan = float(rec.get("yuan") or 0)
        acc["fee_count"] += 1
        acc["fee_yuan"] += yuan
        if yuan >= 1:
            acc["fee_big_count"] += 1
            acc["fee_big_yuan"] += yuan
        else:
            acc["fee_small_count"] += 1
            acc["fee_small_yuan"] += yuan


def _v3_round_metrics(acc: dict) -> dict:
    out = dict(acc)
    for k in ("flow_mb", "month_pkg_mb", "pack_mb", "day_mb"):
        out[k] = round(float(out[k]), 1)
    for k in ("fee_yuan", "fee_big_yuan", "fee_small_yuan"):
        out[k] = round(float(out[k]), 2)
    return out


def _v3_compact_record(r: dict) -> dict:
    """一条到手记录（只含前端台账需要的字段，不带 URL / 内部标记）。"""
    kind = "flow" if r.get("kind") == "flow" else "fee"
    name = str(r.get("name") or "")
    phone_raw = str(r.get("account") or "")
    return {"at": str(r.get("at") or ""), "phone": phone_raw,
            "tail": phone_raw[-4:] if len(phone_raw) >= 4 else phone_raw,
            "src": str(r.get("source") or "其他"), "name": name, "kind": kind,
            "mb": round(float(r.get("size_mb") or 0), 1) if kind == "flow" else 0.0,
            "yuan": round(float(r.get("yuan") or 0), 2) if kind == "fee" else 0.0,
            "bucket": _v3_bucket(r), "voucher": ("券" in name)}


def _v3_view(raw_accounts: list, phones: dict, records: list | None = None) -> dict:
    """给 v3.3 控制台的汇总口径（`/api/state` 的 `v3` 字段）。

    到账流量按真实 2026-12 口径拆 月包 / 券包 / 日包；话费拆 大额(≥¥1) / 碎券；
    只统计 `load_awards` 判为有效且非 ignored/need_recharge/非 flow|fee 的记录，
    口径与 `_awards_view` 完全一致，不展示「待兑」等未同步状态。
    """
    today = TODAY()
    month = today[:7]
    if records is None:
        try:
            C = _common_for_awards()
            records = _cached_value(C.AWARDS_FILE, C.load_awards, copy=False)
        except Exception:
            records = []

    kpi_month = _v3_empty_metrics()
    kpi_today = _v3_empty_metrics()
    by_tail_month: dict = {}
    by_tail_today: dict = {}
    hist_dates = [(date.today() - timedelta(days=6 - i)).isoformat() for i in range(7)]
    hist_idx = {d: i for i, d in enumerate(hist_dates)}
    hist_by_tail: dict = {}
    src_all: dict = {}
    src_by_phone: dict = {}
    ledger: list = []

    for r in records:
        if r.get("ignored") or r.get("need_recharge"):
            continue
        if r.get("kind") not in ("flow", "fee"):
            continue
        ledger.append(_v3_compact_record(r))

    # 旧流水里可能只存了尾号 4 位（如 "6415"）：同一尾号在本批记录里只有唯一完整 11 位号时归并过去，
    # 避免同一号既出现完整号又出现裸尾号（台账胶囊重复、来源占比/小计漏算）。
    short_norm: dict = {}
    for fp in {x["phone"] for x in ledger if len(x["phone"]) == 11}:
        short_norm.setdefault(fp[-4:], []).append(fp)
    for rec in ledger:
        if len(rec["phone"]) != 11:
            cand = short_norm.get(rec["phone"])
            if cand and len(cand) == 1:
                rec["phone"] = cand[0]
                rec["tail"] = cand[0][-4:]

    for rec in ledger:
        tail = rec["tail"]
        if rec["at"].startswith(month):
            bucket = rec["bucket"]
            _v3_add_metric(kpi_month, rec, bucket)
            _v3_add_metric(by_tail_month.setdefault(tail, _v3_empty_metrics()), rec, bucket)
            if rec["kind"] == "flow":
                src = rec["src"]
                mb = float(rec["mb"])
                src_all[src] = src_all.get(src, 0.0) + mb
                ph = rec["phone"]
                if ph:
                    d = src_by_phone.setdefault(ph, {})
                    d[src] = d.get(src, 0.0) + mb
        if rec["at"].startswith(today):
            _v3_add_metric(kpi_today, rec, rec["bucket"])
            _v3_add_metric(by_tail_today.setdefault(tail, _v3_empty_metrics()), rec, rec["bucket"])
        day = rec["at"][:10]
        if day in hist_idx and rec["kind"] == "flow":
            h = hist_by_tail.setdefault(tail, [0.0] * 7)
            h[hist_idx[day]] += float(rec["mb"])

    def _mix(counter: dict) -> list:
        return [{"name": k, "mb": round(float(v), 1)}
                for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))]

    # 账号级元数据（设备分组 / 共享设备号）解析成完整手机号
    phone_of_key = {str(a.get("key") or ""): str(a.get("phone") or a.get("key") or "")
                    for a in raw_accounts if a.get("key")}
    by_phone_raw = {}
    for a in raw_accounts:
        p = str(a.get("phone") or a.get("key") or "")
        if p:
            by_phone_raw.setdefault(p, []).append(a)
    device_peers = {}
    for phone, items in by_phone_raw.items():
        groups = {str(a.get("device_group") or "") for a in items} - {""}
        peers = set()
        for a in items:
            for k in (a.get("xk_shared_with") or []):
                p = phone_of_key.get(str(k), "")
                if p and p != phone:
                    peers.add(p)
        if groups:
            for other, oitems in by_phone_raw.items():
                if other == phone:
                    continue
                if any(str(x.get("device_group") or "") in groups for x in oitems):
                    peers.add(other)
        device_peers[phone] = sorted(peers)

    out_accounts = []
    used_ids: set = set()
    for p, g in phones.items():
        phone = str(g.get("phone") or p or "")
        plats = g.get("plats") or {}
        nat = plats.get("qwhdhub")
        bass = plats.get("BASS")
        base = nat or bass or {}
        phone_tail = phone[-4:] if len(phone) >= 4 else phone
        aid = phone_tail or str(base.get("key") or phone)
        if aid in used_ids:
            aid = f"{aid}-{base.get('key') or len(used_ids)}"
        used_ids.add(aid)
        dev_items = [x for x in (nat, bass) if isinstance(x, dict)]
        dev_src = next((x for x in dev_items if str(x.get("device_group") or "")), base)
        mm = _v3_round_metrics(by_tail_month.get(phone_tail, _v3_empty_metrics()))
        tm = _v3_round_metrics(by_tail_today.get(phone_tail, _v3_empty_metrics()))
        hist = [round(float(x), 1) for x in hist_by_tail.get(phone_tail, [0.0] * 7)]
        last_runs = [str((x.get("stats") or {}).get("last_run") or "")
                     for x in (nat, bass) if isinstance(x, dict)]
        last_run = max([x for x in last_runs if x] or [""])
        out_accounts.append({
            "id": aid, "key": str(base.get("key") or phone_tail),
            "phone": phone, "tail": phone_tail,
            "region": str(base.get("region") or ""),
            "type": str(base.get("account_type") or "normal"),
            "device_group": str(dev_src.get("device_group") or ""),
            "device_model": str(dev_src.get("device_model") or ""),
            "shared_with": device_peers.get(phone, []),
            "has_nat": bool(nat), "has_bass": bool(bass),
            "has_bark": any(bool(x.get("has_bark")) for x in dev_items),
            "has_sendkey": any(bool(x.get("has_sendkey")) for x in dev_items),
            "has_pushplus": any(bool(x.get("has_pushplus")) for x in dev_items),
            "nat_file": str(nat.get("file") or "").replace("\\", "/") if isinstance(nat, dict) else "",
            "bass_file": str(bass.get("file") or "").replace("\\", "/") if isinstance(bass, dict) else "",
            "nat_key": str(nat.get("key") or "") if isinstance(nat, dict) else "",
            "bass_key": str(bass.get("key") or "") if isinstance(bass, dict) else "",
            "last_run": last_run,
            "last_error": "",
            "earn": {"month_mb": mm["flow_mb"], "month_pkg_mb": mm["month_pkg_mb"],
                     "pack_mb": mm["pack_mb"], "day_mb": mm["day_mb"],
                     "today_mb": tm["flow_mb"],
                     "month_yuan": mm["fee_yuan"], "month_fee_n": mm["fee_count"],
                     "today_yuan": tm["fee_yuan"], "today_fee_n": tm["fee_count"]},
            "hist": hist,
        })

    return {"month": month, "today": today,
            "kpi": {"month": _v3_round_metrics(kpi_month),
                    "today": _v3_round_metrics(kpi_today)},
            "accounts": out_accounts,
            "ledger": {"records": ledger[:600]},
            "source_mix": {"all": _mix(src_all),
                           "by_phone": {ph: _mix(d) for ph, d in src_by_phone.items()}}}


_SCHED_KIND_BY_NAME = {v[0]: k for k, v in SCHED_DEF.items()}
# seq/written/floor：每次读取领一个序号，只有比已写入的更新、且晚于最近一次
# 失效（注册/注销/显式刷新）才允许写回 —— 防止过期的后台读覆盖新结果。
_SCHED_CACHE = {"at": 0.0, "data": [], "ok": None, "th": None, "seq": 0, "written": 0, "floor": 0}
_SCHED_FAIL_BACKOFF = 60.0   # 读失败后把时间戳往回拨这么多，90s ttl 下约 30s 后重试
_SCHED_LOCK = threading.Lock()


def _sched_bg_refresh():
    """后台读一次真实状态。冷启动时用它，首屏就不必等 PowerShell。"""
    with _SCHED_LOCK:
        th = _SCHED_CACHE.get("th")
        if th is not None and th.is_alive():
            return
        t = threading.Thread(target=_sched_read_sync, daemon=True)
        _SCHED_CACHE["th"] = t
        t.start()


def _sched_wait(timeout: float = 20.0):
    """等后台那次读取落盘（测试与显式刷新用）。"""
    with _SCHED_LOCK:
        th = _SCHED_CACHE.get("th")
    if th is not None:
        th.join(timeout)


def _sched_state(ttl: float = 90.0) -> list:
    """取计划任务状态：stale-while-revalidate，绝不让请求线程等 PowerShell。

    读一次要起 PowerShell（最长 12 秒）。原先它挡在 /api/state 里，
    首屏要等它读完才渲染 —— 打开程序先白屏十几秒。

    ttl > 0 时只走缓存：没过期直接返回；过期了也先返回旧值，交给后台线程
    去刷新（同一时刻最多一个刷新在跑）。ttl <= 0 是显式同步读（注册/注销后
    要立刻读真值），保持原来的阻塞语义。
    """
    if ttl <= 0:
        return _sched_read_sync()
    now = time.time()
    with _SCHED_LOCK:
        if now - _SCHED_CACHE["at"] < ttl:
            return _SCHED_CACHE["data"]
    _sched_bg_refresh()
    with _SCHED_LOCK:
        return _SCHED_CACHE["data"]


def _sched_read_sync() -> list:
    """读取 Windows 计划任务的**真实**状态：是否注册 / 实际触发时间 / 下次 / 上次结果。

    页面上原来只有「注册/注销」按钮，看不出任务到底有没有在跑；输入框里还是写死的
    默认时刻（与真实注册时间可能不一致，点一下就静默改掉）。这里把系统里的真相读出来。

    每次读取都要起一个 PowerShell，所以由 _sched_state 负责缓存与异步；
    读取失败（被策略拦 / 超时）时返回上一次的结果，不抛给页面。
    """
    with _SCHED_LOCK:
        _SCHED_CACHE["seq"] = my = _SCHED_CACHE.get("seq", 0) + 1
    now = time.time()
    data = None
    try:
        if IS_WIN:
            ps = _scheduler().state_script()
            p = subprocess.run(WindowsScheduler.command(ps, False),
                               capture_output=True, timeout=12, creationflags=NO_WINDOW)
            raw = (p.stdout or b"").decode("utf-8", errors="replace").strip()
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    data = [data]
                if not isinstance(data, list):
                    data = None
        else:
            data = _scheduler().query()
    except Exception:
        data = None
    if data is None:
        with _SCHED_LOCK:
            if not _sched_may_write(my):
                return _SCHED_CACHE["data"]
            # 读失败与「一个都没注册」要分得开，否则界面会把新用户误报成被策略拦
            _SCHED_CACHE["ok"] = False
            # 失败也记时间（按 90s 缓存折算约 30s 后再试）：否则每秒一次的轮询
            # 会让后台一个接一个地起 PowerShell。
            _SCHED_CACHE["at"] = now - _SCHED_FAIL_BACKOFF
            return _SCHED_CACHE["data"]

    out = []
    for d in data:
        at = str(d.get("at") or "")
        code = d.get("code")
        # 267011 = 从未运行；此时系统给的 LastRunTime 是 1999-11-30 这类占位值，
        # 直接显示会让人以为「刚跑过一次」，所以清掉。
        last = "" if code == 267011 else str(d.get("last") or "")
        kind = _SCHED_KIND_BY_NAME.get(d.get("name") or "", "")
        out.append({
            "name": d.get("name") or "",
            "kind": kind,
            "log": SCHED_LOG.get(kind, ""),
            "state": d.get("state") or "",
            # StartBoundary 形如 2026-11-20T06:03:00+08:00，取 HH:MM 回填输入框
            "time": at[11:16] if len(at) >= 16 and at[10] == "T" else (at if _valid_hhmm(at) else ""),
            "next": str(d.get("next") or ""),
            "last": last,
            "code": code,
        })
    with _SCHED_LOCK:
        if not _sched_may_write(my):
            return _SCHED_CACHE["data"]     # 已有更新的结果或期间失效过：丢弃本次
        _SCHED_CACHE["written"] = my
        _SCHED_CACHE["at"] = now
        _SCHED_CACHE["data"] = out
        _SCHED_CACHE["ok"] = True
    return out


def _sched_may_write(my: int) -> bool:
    """调用方持 _SCHED_LOCK。"""
    return my > _SCHED_CACHE.get("written", 0) and my > _SCHED_CACHE.get("floor", 0)


def _list_seckill_sessions() -> list:
    """列出已保存的活动会话（按账号），供控制台展示秒杀就绪状态。

    会话实测寿命 2 小时，所以同时算出剩余时间——这决定能不能赶上 12 点开抢。
    """
    out = []
    for f in sorted(_data_dir().glob("seckill_session_*.json")):
        try:
            o = load_json(f) or {}
            at = o.get("at") or ""
            exp = o.get("expires_at") or ""
            left_min = None
            if exp:
                try:
                    # 本模块是 from datetime import datetime，写成 datetime.datetime
                    # 会抛 AttributeError 并被下面吞掉，剩余分钟就永远是 null
                    left_min = round((datetime.fromisoformat(exp)
                                      - datetime.now()).total_seconds() / 60)
                except Exception as e:
                    _swallow("token.expires_at", e)
            out.append({
                "file": f.name,
                "phone": o.get("phone") or "",
                "at": at,
                "expires_at": exp,
                "left_min": left_min,
                "keys": list((o.get("cookie") or {}).keys()),
            })
        except Exception as e:
            _swallow("token_probe.read", e)
    return out


def _load_json_safe(p: Path):
    """读一份状态 json；文件没变时命中 mtime 缓存（返回深拷贝）。"""
    return _cached_json(p, {})


LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
# HAR 走浏览器上传时会被 JSON 包裹（体积再涨一点），实测抓包文件常在 20~70MB。
# 64MB 上限会把正常 HAR 直接拒掉（413），所以放宽到 256MB。
MAX_BODY = 256 * 1024 * 1024


def _host_of(value) -> str:
    """从 Host / Origin 头里取出主机名（去掉协议、端口、路径）。"""
    v = str(value or "").strip().lower()
    if "://" in v:
        v = v.split("://", 1)[1]
    v = v.split("/", 1)[0]
    if v.startswith("["):
        return v.split("]")[0] + "]"
    return v.rsplit(":", 1)[0] if ":" in v else v


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _local_only(self) -> bool:
        """只接受本机来源，挡住 DNS rebinding 与恶意网页的跨站请求。

        服务虽然只监听 127.0.0.1，但浏览器里任何网页都能向它发请求；
        POST 用 text/plain 属「简单请求」不触发预检，所以必须自己校验来源。
        """
        if _host_of(self.headers.get("Host")) not in LOCAL_HOSTS:
            return False
        origin = self.headers.get("Origin")
        return not origin or _host_of(origin) in LOCAL_HOSTS

    def _auth(self) -> ServerAuth:
        """取当前服务实例的策略；测试里用 __new__ 造的 Handler 回退到本机模式。"""
        return getattr(getattr(self, "server", None), "auth", LOCAL_AUTH)

    def _bearer_ok(self, token: str) -> bool:
        header = str(self.headers.get("Authorization") or "").strip()
        scheme, _, provided = header.partition(" ")
        if scheme.lower() != "bearer":
            return False
        return webauth.verify_token(token, provided.strip())

    def _authorized(self) -> bool:
        """每个请求（含读）的统一准入检查。

        默认（本机）沿用原 _local_only 的 Host/Origin 校验，行为不变；
        远程模式要求 Host 与 Origin 都在显式白名单内，并校验 Bearer token。
        """
        auth = self._auth()
        if not auth.remote:
            return self._local_only()
        if not webauth.valid_host_origin(
                self.headers.get("Host", ""), self.headers.get("Origin"),
                auth.authorities):
            return False
        return self._bearer_ok(auth.token)


    def _send(self, code, ctype, data: bytes):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionError, OSError):
            # 页面每秒轮询，关页/切页时浏览器会掐断连接。
            # 不接住就会往 stderr 打一整段 traceback，看着像服务崩了。
            self.close_connection = True

    def _json(self, obj, code=200):
        self._send(code, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False).encode())

    def do_GET(self):
        if not self._authorized():
            self._json({"err": "forbidden"}, 403)
            return
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            p = _static_path("index.html")
            data = p.read_bytes() if p is not None else INDEX_HTML.encode()
            self._send(200, "text/html; charset=utf-8", data)
        elif u.path.startswith("/static/"):
            fname = u.path[len("/static/"):]
            ctype = STATIC_FILES.get(fname)
            p = _static_path(fname) if ctype else None
            if p is None:
                self._json({"err": "not found"}, 404)
            else:
                self._send(200, ctype, p.read_bytes())
        elif u.path == "/favicon.ico":
            ico = BASE / "app.ico"
            if ico.is_file():
                self._send(200, "image/x-icon", ico.read_bytes())
            else:
                self._send(204, "image/x-icon", b"")
        elif u.path == "/api/state":
            self._json(build_state())
        elif u.path == "/api/check_update":
            self._json(check_update())
        elif u.path == "/api/logs":
            try:
                since = int((q.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            lines = RUNNER.logs_since(since)
            self._json({"lines": lines, "running": RUNNER.running, "label": RUNNER.label})
        elif u.path == "/api/tasklog":
            data = read_task_log((q.get("name") or [""])[0], (q.get("tail") or ["200"])[0])
            if data is None:
                self._json({"err": "未知日志名"}, 404)
            else:
                self._json(data)
        else:
            self._json({"err": "not found"}, 404)

    def do_POST(self):
        if not self._authorized():
            self._json({"err": "forbidden"}, 403)
            return
        u = urlparse(self.path)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if u.path == "/api/har_upload":
            # 要求 application/octet-stream：跨站「简单请求」发不出这个类型，会被预检挡住
            if ctype != "application/octet-stream":
                self._json({"err": "需要 application/octet-stream"}, 415)
                return
            if n > MAX_BODY:
                self._json({"err": "请求体过大"}, 413)
                return
            if n <= 0:
                self._json({"ok": False, "err": "空文件或缺少 Content-Length"}, 400)
                return
            q = parse_qs(u.query)
            key = (q.get("key") or [""])[0].strip() or None
            try:
                text = self.rfile.read(n).decode("utf-8", errors="ignore")
                self._json(_import_har_text(text, key=key))
            except Exception as e:
                self._json({"ok": False, "err": str(e)}, 500)
            return
        # 要求 application/json：跨站「简单请求」发不出这个类型，会被预检挡住
        if ctype != "application/json":
            self._json({"err": "需要 application/json"}, 415)
            return
        if n > MAX_BODY:
            self._json({"err": "请求体过大"}, 413)
            return
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if u.path == "/api/action":
            try:
                self._json(do_action(body))
            except Exception as e:
                self._json({"ok": False, "err": str(e)}, 500)
        else:
            self._json({"err": "not found"}, 404)


# ======================================================================
# 前端页面（拆分 static/index.html + app.css + app.js，热读取）
# ======================================================================

STATIC_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "js/core.js": "application/javascript; charset=utf-8",
    "js/dash.js": "application/javascript; charset=utf-8",
    "js/activities.js": "application/javascript; charset=utf-8",
    "js/ops.js": "application/javascript; charset=utf-8",
    "js/runner.js": "application/javascript; charset=utf-8",
    "js/logs.js": "application/javascript; charset=utf-8",
    "js/update.js": "application/javascript; charset=utf-8",
}
STATIC_JS_FILES = (
    "js/core.js", "js/dash.js", "js/activities.js", "js/ops.js",
    "js/runner.js", "js/logs.js", "js/update.js", "app.js",
)


def _static_path(name: str):
    """返回白名单内 static/ 文件路径（磁盘优先，冻结态回退 _MEIPASS）。"""
    if name not in STATIC_FILES:
        return None
    candidates = [BASE / "static" / name]
    if getattr(sys, "frozen", False):
        candidates.append(Path(getattr(sys, "_MEIPASS", str(BASE))) / "static" / name)
    for path in candidates:
        if path.is_file():
            return path
    return None


def _load_frontend() -> str:
    """读取前端主页面（单独放 static/index.html，便于格式化与 lint）。

    冻结成 exe 后页面在 PyInstaller 的解包目录里（_MEIPASS），源码运行时在项目根目录。
    两处都找不到就直接报错退出，而不是启动一个空白控制台。

    顺序上**先看 exe 旁边的 static/**：改完界面不用重新打包就能生效，
    只有把 exe 单独拷到别处（旁边没有 static/）时才回退到打包进去的那份。
    早先是 _MEIPASS 优先，结果「改了 index.html、exe 里还是老界面」。
    """
    path = _static_path("index.html")
    if path is not None:
        return path.read_text(encoding="utf-8")
    raise SystemExit("缺少 static/index.html：请把它与程序放在同一目录"
                     "（打包时由 spec 的 datas 带上）")


def load_frontend_js() -> str:
    """按加载顺序拼接全部前端 JS 模块，供单测检查。"""
    parts = []
    for name in STATIC_JS_FILES:
        p = _static_path(name)
        if p is not None:
            parts.append(p.read_text(encoding="utf-8"))
    return "\n".join(parts)


def load_frontend_bundle() -> str:
    """拼接前端静态文件（index.html + app.css + JS 模块），供单测扫描。"""
    parts = []
    for name in ("index.html", "app.css") + STATIC_JS_FILES:
        p = _static_path(name)
        if p is not None:
            parts.append(p.read_text(encoding="utf-8"))
    return "\n".join(parts)


INDEX_HTML = _load_frontend()


# ======================================================================
# 入口
# ======================================================================

class ConsoleServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 的 SO_REUSEADDR 允许绑到**已在监听**的端口：两个实例会抢同一个端口，
    # 请求随机落到旧实例上（表现为「改了代码但界面没变」）。这里关掉它，
    # 端口被占就老实顺延；POSIX 保留 reuse，避免重启时被 TIME_WAIT 卡住。
    allow_reuse_address = os.name != "nt"


def make_server(host=DEFAULT_HOST, port=None, auth=None):
    """绑定端口，返回 (server, 错误说明)。

    默认仍在 127.0.0.1 上从 PORT 起顺延 10 个端口，行为不变；
    远程绑定时端口写在 Host 白名单里，顺延会让白名单失效，所以只试一次。
    """
    port = PORT if port is None else int(port)
    if not _is_loopback(host) and not (auth and auth.remote and auth.token):
        return None, "非回环地址必须启用 token 认证，拒绝启动。"
    if _is_loopback(host):
        candidates = range(port, port + 11)
        exhausted = f"端口 {port}~{port + 10} 均被占用，请关闭占用程序后重试。"
    else:
        candidates = (port,)
        exhausted = f"无法绑定 {host}:{port}，请检查端口占用与地址是否属于本机。"
    for candidate in candidates:
        try:
            srv = ConsoleServer((host, candidate), Handler)
            srv.auth = auth or LOCAL_AUTH
            return srv, ""
        except OSError as e:
            _swallow("server.bind", e)
            continue
    return None, exhausted


def alert(msg: str):
    """无窗口环境下的错误提示：Windows 弹原生对话框，其它平台打印。"""
    print(msg)
    if IS_WIN:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "签到控制台", 0x10)
        except Exception as e:
            _swallow("alert.messagebox", e)


def _install_sigterm(srv):
    """容器里 tini 转发 SIGTERM：从独立线程 shutdown，避免阻塞 serve_forever。"""
    def handler(signum, frame):     # noqa: ARG001 - signal 回调签名固定
        threading.Thread(target=srv.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, handler)
    except (AttributeError, ValueError) as e:
        _swallow("server.sigterm", e)


def main(argv=None) -> int:
    """浏览器模式入口：python dashboard.py / run_gui.bat。

    这个入口原先根本不存在——模块只有定义没有启动代码，
    run_gui.bat 双击后进程秒退，既不监听也不开浏览器，还不报错。

    远程/容器模式：--host 非回环时必须提供 token，否则拒绝启动；
    请求侧由 Handler._authorized 统一校验 Bearer 与 Host/Origin。
    """
    args = server_argument_parser().parse_args([] if argv is None else argv)
    try:
        cfg = resolve_server_config(args)
    except ValueError as e:
        alert(f"拒绝启动：{e}")
        return 2
    ok, msg = preflight(force=True)
    if not ok:
        alert(msg)          # 界面照常起，让用户看得到说明再去装 Python
    if not cfg.remote and cfg.host == DEFAULT_HOST and cfg.port == PORT:
        srv, err = make_server()    # 保持原调用方式，桌面版行为完全不变
    else:
        srv, err = make_server(cfg.host, cfg.port,
                               ServerAuth(cfg.remote, cfg.token, cfg.authorities))
    if srv is None:
        alert(err)
        return 1
    port = srv.server_address[1]
    if cfg.remote:
        print(f"签到控制台已启动：http://{cfg.host}:{port}\n"
              "远程模式：每个请求都必须携带 Authorization: Bearer <token>，"
              "并经 Host/Origin 白名单校验。")
    else:
        url = f"http://127.0.0.1:{port}"
        print(f"签到控制台已启动：{url}\n关闭本窗口即退出。")
        try:
            webbrowser.open(url)
        except Exception as e:
            _swallow("webbrowser.open", e)
    _install_sigterm(srv)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        close = getattr(srv, "server_close", None)
        if close:
            close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
