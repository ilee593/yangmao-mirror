#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中国移动 App「签到领流量/话费」自动签到脚本
================================================

依据抓包逆向的接口链路（wx.10086.cn / qwhdhub mark31 活动）：

  1. GET  /qwhdsso/login?actUrl=<活动页>        取得内嵌一次性 sid 的登录中转页
  2. POST /qwhdsso/appTokenLogin?sid=...        用 App 票据换取活动页跳转 URL
  3. GET  <活动页?token=QWHDSSOD...>            服务器 Set-Cookie: QWHD_SESSION_TOKEN (30分钟)
  4. POST /qwhdhub/api/mark/mark31/markstatus   查询签到状态（幂等保护）
  5. POST /qwhdhub/api/mark/mark31/domark       执行签到 {"date":"YYYYMMDD"}
  6. (可选) POST /qwhdhub/api/mark/mark31/taskAward/<id>  领取连签奖励

配置来源（优先级：环境变量 > config.json > 默认值）：
  CMCC_APP_TOKEN     App 原生票据，形如 "JSESSIONID=...; UID=...; ticketID=NingBo"（需抓包获取）
  CMCC_PHONE         手机号（用于生成 userCheckId = 手机号十六进制）
  CMCC_PROVINCE_CODE 省编码，如 591（福建）；不填则按「未识别」留空，导入抓包会自动写入
  CMCC_CITY_CODE     市编码，如 0596（漳州）；同上
  CMCC_ACTIVITY_ID   活动 ID，默认 1021122301
  CMCC_CHANNEL_ID    渠道 ID，默认 P00000109876
  CMCC_SERVERCHAN_SENDKEY / CMCC_BARK_URL  通知渠道（可选）

用法：
  python3 cmcc_sign.py --config config.json            # 常规签到
  python3 cmcc_sign.py --dry-run                       # 只查状态不签到
  python3 cmcc_sign.py --claim                         # 签到后尝试领取连签奖励
  python3 cmcc_sign.py --delay 600                     # 启动前随机延迟 0~600 秒（防风控）

退出码：0 = 签到成功或今日已签；1 = 失败（便于 CI 判断）
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import ssl
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter

import region
from common import (_swallow, app_base, assert_safe_url, atomic_write_json,
                    emit_result, file_lock, load_global_settings, load_json,
                    notify as _common_notify, record_award, setup_utf8, update_json)

# ---------------------------------------------------------------- 常量

BASE = "https://wx.10086.cn"
SSO_LOGIN = BASE + "/qwhdsso/login"
API_MARK = BASE + "/qwhdhub/api/mark"

# 与抓包完全一致的 App WebView UA（服务端校验 leadeon 标识）
USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148/wkwebview "
    "leadeon/12.5.2/CMCCIT"
)

log = logging.getLogger("cmcc_sign")


class LegacyTLSAdapter(HTTPAdapter):
    """wx.10086.cn 前端网关只接受老式 TLS 套件（如 ECDHE-RSA-AES128-SHA），
    Python 默认的现代 GCM 套件会在握手阶段被拒（handshake failure）。"""

    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")
        # h.app.coc 等旧网关还会要求不安全的重协商。Python 3.12+ 暴露了常量，
        # 3.11 及以下没有这个名字，但 OpenSSL 的 SSL_OP_LEGACY_SERVER_CONNECT
        # 就是 0x4，直接置位同样有效（3.11 + OpenSSL 3.0 实测可用）。
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


# ---------------------------------------------------------------- 配置

class Config:
    def __init__(self, path: str | None):
        file_cfg = {}
        self.config_path = str(Path(path).resolve()) if path else ""
        if path and Path(path).exists():
            file_cfg = json.loads(Path(path).read_text(encoding="utf-8"))
        env = os.environ

        self.app_token = env.get("CMCC_APP_TOKEN", file_cfg.get("app_token", ""))
        self.phone = env.get("CMCC_PHONE", file_cfg.get("phone", ""))
        # 地区不再给默认省份：以前默认 731/0731（湖南），没识别的号会被悄悄当成湖南号。
        # 抓包导入会写入真实值；留空时登录前打一条提示（见 exchange_session）。
        self.province_code = str(env.get("CMCC_PROVINCE_CODE", file_cfg.get("province_code", "")) or "")
        self.city_code = str(env.get("CMCC_CITY_CODE", file_cfg.get("city_code", "")) or "")
        self.carrier_operator = file_cfg.get("carrier_operator", "002")
        self.app_version_code = file_cfg.get("app_version_code", "12.5.2")
        # 领券中心的 UID（HAR 导入写入），优先于 app_token 里的 UID
        self.voucher_uid = env.get("CMCC_VOUCHER_UID", file_cfg.get("voucher_uid", ""))
        self.activity_id = env.get("CMCC_ACTIVITY_ID", file_cfg.get("activity_id", "1021122301"))
        self.channel_id = env.get("CMCC_CHANNEL_ID", file_cfg.get("channel_id", "P00000109876"))
        # 推送通道：账号里没配就取设置页的全局配置（设置一次，所有账号通用）
        gs = load_global_settings()
        self.serverchan_sendkey = (env.get("CMCC_SERVERCHAN_SENDKEY", file_cfg.get("serverchan_sendkey", ""))
                                   or gs.get("serverchan_sendkey", "")).strip()
        self.bark_url = (env.get("CMCC_BARK_URL", file_cfg.get("bark_url", ""))
                         or gs.get("bark_url", "")).strip()
        self.pushplus_token = (env.get("CMCC_PUSHPLUS_TOKEN")
                               or file_cfg.get("pushplus_token", "")
                               or gs.get("pushplus_token", "")).strip()

    @property
    def act_url(self) -> str:
        return f"{BASE}/qwhdhub/qwhdmark/{self.activity_id}?channelId={self.channel_id}"

    def validate(self) -> str | None:
        if not self.app_token:
            return "缺少 app_token（CMCC_APP_TOKEN 或 config.json）"
        if not self.phone or not re.fullmatch(r"1\d{10}", self.phone):
            return "缺少合法手机号（CMCC_PHONE 或 config.json）"
        return None


# ---------------------------------------------------------------- 会话建立

def api_headers(referer: str) -> dict:
    """活动 API 的固定头（抓包还原，缺一可能被拦）。"""
    return {
        "accept": "*/*",
        "content-type": "application/json;charset=UTF-8",
        "origin": BASE,
        "referer": referer,
        "login-check": "1",
        "x-requested-with": "XMLHttpRequest",
    }


def jwt_cache_file(cfg: Config) -> Path:
    """jwt 缓存按手机尾号隔离（jwt 与账号绑定，换号配置时防止用到旧账号的凭证）。"""
    return app_base() / f".cmcc_jwt_cache_{cfg.phone[-4:]}.json"


def load_jwt_cache(cfg: Config) -> tuple[str, float] | None:
    """返回 (jwt, 凭证链起点 first_seen)，无可用缓存时返回 None。"""
    try:
        data = json.loads(jwt_cache_file(cfg).read_text(encoding="utf-8"))
        # 缓存记录签发时的手机号，与当前配置不一致则视为串号，弃用
        if data.get("phone") != cfg.phone:
            return None
        if time.time() - data.get("saved_at", 0) < 30 * 86400:  # 至少 30 天内的缓存值得尝试
            jwt = data.get("jwt")
            if jwt:
                return jwt, data.get("first_seen") or data.get("saved_at", time.time())
    except Exception as exc:
        if not isinstance(exc, FileNotFoundError):
            _swallow("sign.jwt_read", exc)
    return None


def save_jwt_cache(cfg: Config, jwt: str | None):
    """回写最新 jwt。first_seen 记录凭证链起点（首次引导时间）并跨次保持，
    用于统计这条凭证链从第一次建立到现在存活了多久。

    注意：jwt 只是登录时的附带产物，实测无法单独用于登录（见 exchange_session）。
    """
    if not jwt:
        return
    try:
        path = jwt_cache_file(cfg)
        first_seen = time.time()
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if old.get("phone") == cfg.phone and old.get("first_seen"):
                first_seen = old["first_seen"]
        except Exception as exc:
            if not isinstance(exc, FileNotFoundError):
                _swallow("sign.jwt_first_seen", exc)
        atomic_write_json(path, {"jwt": jwt, "phone": cfg.phone,
                                 "first_seen": first_seen, "saved_at": time.time()})
    except Exception as exc:
        _swallow("sign.jwt_write", exc)


def exchange_session(cfg: Config, *, use_jwt_cache=True) -> tuple[requests.Session, str]:
    """走 SSO 换取活动会话；同一账号的 jwt 缓存读写按账号串行。

    jwt 缓存是「读旧→换新→写回」的链。qwhd / 漳州翻卡 / 周三充值 / 秒杀
    可能并行跑同一账号，若同时换票，后写的旧链可能盖掉新 jwt，之后再续期
    就会失败。这里按账号加文件锁，把整段换票串行化。
    """
    if not use_jwt_cache:
        return _exchange_session_impl(cfg, use_jwt_cache=False)
    with file_lock(jwt_cache_file(cfg), timeout=300):
        return _exchange_session_impl(cfg, use_jwt_cache=True)


def _exchange_session_impl(cfg: Config, *, use_jwt_cache=True) -> tuple[requests.Session, str]:
    """走 SSO 换取活动会话（QWHD_SESSION_TOKEN 落在 session cookie 里）。

    返回 (session, referer)。referer 是带 token 的活动页地址，后续 API 都要带。

    凭证策略（2026-11-20 实测复核，结论已修正）：

    - App 的 appTokenLogin 请求体里 `jwtToken` 与 `token` **总是同时出现**，
      App 端两个值都是现成的。
    - **实测：只传 `jwtToken`（token 留空或伪造）一律返回「APP登录状态已过期」**。
      对照实验（同一份 jwt）：
        A. jwt + token=""        → FAILED
        B. jwt + 伪造 token       → FAILED
        C. jwt + 真实 app_token   → SUCCESS
      说明服务端真正校验的是 `token`（App 票据），`jwtToken` 单独用通不过。
    - **2026-12-01 复测：服务端已放开**，只带缓存 jwt 的第②步现在能成功（4 个号
      凭证链龄 1.7~11.5 天仍在续）。策略可能再变，所以失败时仍立即回落到第③步。
    - 登录成功后服务端会下发新的 jwt 与 QWHD_SESSION_TOKEN，jwt 仍写回缓存备用
      （它可能用于 App 的其它接口，HAR 里没有直接使用的痕迹）。
    - 净效果：jwt 链只要每天至少续一次就不断；app_token 寿命很短，只在 jwt 失效、
      回落第③步时才需要。
    """
    s = requests.Session()
    # 直连：绕过系统/环境变量代理，避免本机抓包工具的 MITM 证书干扰 SSL 验证
    s.trust_env = False
    s.mount("https://", LegacyTLSAdapter())
    s.headers.update({"user-agent": USER_AGENT, "accept-language": "zh-CN,zh-Hans;q=0.9"})

    # ① 登录中转页，提取一次性 sid
    r = s.get(SSO_LOGIN, params={"dlwmh": "true", "actUrl": cfg.act_url}, timeout=30)
    r.raise_for_status()
    m_app = re.search(r"loginPath\s*=\s*'([^']+)'", r.text)
    if not m_app:
        raise RuntimeError("登录页未返回 sid，SSO 入口可能已变更")
    login_url = BASE + "/qwhdsso" + m_app.group(1)

    if not region.of_config(cfg)[0]:
        log.warning("未识别该号的省份/地市，登录时不带地区；导入一次抓包即可自动识别")
    base_body = {
        "provinceCode": cfg.province_code,
        "cityCode": cfg.city_code,
        "userCheckId": format(int(cfg.phone), "x"),  # 手机号转十六进制（前端 parseFloat().toString(16) 的等价实现）
        "carrierOperator": cfg.carrier_operator,
        "appVersionCode": cfg.app_version_code,
        "took": random.randint(120, 900),
    }

    # ② 尝试用缓存 jwt 免票据续期（2026-12-01 实测可用；失败回落 ③）
    resp = None
    cached = load_jwt_cache(cfg) if use_jwt_cache else None
    if cached:
        jwt_str, jwt_first_seen = cached
        r = s.post(login_url, json={**base_body, "jwtToken": jwt_str, "token": ""}, timeout=30)
        try:
            cand = r.json()
        except ValueError:
            cand = {}
        if cand.get("code") == "SUCCESS":
            resp = cand
            log.info("jwt 续期成功（未使用 app_token，凭证链已 %.1f 天）",
                     (time.time() - jwt_first_seen) / 86400)
        else:
            # 缓存 jwt 过期是常态（每次签到都可能是上一轮留下的旧票），
            # 真正有信息量的是后面的 appTokenLogin 结果，这条降成 debug 免得每天刷屏。
            log.debug("jwt 续期失败(%s)，回落 appTokenLogin 引导", cand.get("msg"))

    # ③ 回落：app_token 引导登录（首次配置或 jwt 失效后）
    if resp is None:
        r = s.post(login_url, json={**base_body, "jwtToken": None, "token": cfg.app_token}, timeout=30)
        resp = r.json()
        if resp.get("code") != "SUCCESS":
            # App 票据失效是脚本唯一的"需要人工介入"场景
            raise RuntimeError(
                f"appTokenLogin 失败: {resp.get('code')} {resp.get('msg')} —— "
                "通常是 app_token 过期，请重新抓包更新凭证"
            )

    data = resp["data"]
    if use_jwt_cache:
        save_jwt_cache(cfg, data.get("jwt"))
    learn_region(cfg, data)

    # ③ 访问带 token 的活动页，服务器 Set-Cookie: QWHD_SESSION_TOKEN
    # URL 来自服务端响应，按 SSRF 防护约束在 wx.10086.cn 域内，且不跟随重定向
    assert_safe_url(data["url"], allowed_hosts={"wx.10086.cn"})
    r = s.get(data["url"], timeout=30, allow_redirects=False)
    r.raise_for_status()
    # 不同 hub 落不同令牌名（qwhdhub → QWHD_SESSION_TOKEN，hlwyxhdhub → HLWHD_SESSION_TOKEN），
    # 同一 jwt 跨 hub 通用，故按后缀匹配
    if not any(n.endswith("SESSION_TOKEN") for n in s.cookies.keys()):
        raise RuntimeError("未取得活动会话令牌，会话兑换失败")
    token_name = next(n for n in s.cookies.keys() if n.endswith("SESSION_TOKEN"))
    log.info("活动会话建立成功（%s）", token_name)
    return s, data["url"]


def learn_region(cfg: Config, data) -> None:
    """登录响应里若带地区字段，就以服务端为准记进账号配置（尽力而为，读不到不动）。

    只改 province_code / city_code 两个字段；环境变量指定了地区时以环境变量为准，不回写。
    """
    prov, city = region.from_login_data(data)
    if not prov:
        return
    old = region.of_config(cfg)
    if (prov, city or old[1]) == old:
        return
    city = city or (old[1] if old[0] == prov else "")
    log.info("登录响应给出地区：%s（原配置：%s）", region.label(prov, city), region.label(*old))
    cfg.province_code, cfg.city_code = prov, city
    path = getattr(cfg, "config_path", "")
    if not path or os.environ.get("CMCC_PROVINCE_CODE") or not Path(path).exists():
        return

    def merge(cur):
        cur["province_code"], cur["city_code"] = prov, city
    try:
        update_json(Path(path), merge, indent=2)
    except (OSError, ValueError, TypeError) as e:
        log.debug("地区写回配置失败：%s", type(e).__name__)


# ---------------------------------------------------------------- 业务接口

def query_markstatus(s: requests.Session, referer: str) -> dict:
    r = s.post(f"{API_MARK}/mark31/markstatus", json={}, headers=api_headers(referer), timeout=30)
    r.raise_for_status()
    resp = r.json()
    if resp.get("code") != "SUCCESS":
        raise PermissionError(f"markstatus 失败: {resp.get('code')} {resp.get('msg')}")
    return resp["data"]


def do_mark(s: requests.Session, referer: str, date: str) -> dict:
    r = s.post(f"{API_MARK}/mark31/domark", json={"date": date}, headers=api_headers(referer), timeout=30)
    r.raise_for_status()
    return r.json()


def claimable_award_ids(status_data: dict) -> list[tuple[str, str]]:
    """从 markstatus 各池挑出「已达标但未领」的累计/连签/满签任务 ID。

    抓包 2026-11-23 实测：21 签奖励（id=272903）领奖前在 accumulateTaskInfo 里
    status=null、lackDay=null，并不在 taskAwardChance（恒为空数组）；
    点领奖后才变 status="1"。所以只扫 taskAwardChance 会漏掉绝大多数门槛奖。

    判定规则（与服务端一致）：
      - lackDay 非空 → 还差几天，未达标，不领（如满签 30 天差 9 天）
      - status == "1"  → 已领过，跳过（重复领返回「任务状态异常」）
      - 其余（status 为 null/0、lackDay 为 null/0）→ 可领
    同一 ID 可能同时出现在多个池，按首次出现去重。
    """
    out: list[tuple[str, str]] = []
    seen = set()
    pools = (("taskAwardChance", "连签机会"),
             ("accumulateTaskInfo", "累计签到"),
             ("myTaskInfo", "签到任务"),
             ("fullmarkTask", "满签"))
    for key, label in pools:
        pool = status_data.get(key) or []
        if isinstance(pool, dict):   # fullmarkTask 实测返回单个对象而非数组
            pool = [pool]
        for task in pool:
            if not isinstance(task, dict):
                continue
            tid = str(task.get("id") or "").strip()
            if not tid or tid in seen:
                continue
            lack = task.get("lackDay")
            if lack not in (None, "", 0, "0"):
                continue
            if str(task.get("status") or "").strip() == "1":
                continue
            seen.add(tid)
            out.append((tid, label))
    return out


def activate_sign_prize(s: requests.Session, use_url: str) -> str:
    """激活「(需激活)」类签到奖（如 23签200MB日包 → 灵犀超级加倍活动页）。

    2026-12-23 抓包：useUrl 指向 /qwhdhub/diy-client/<活动ID>，页面会取
    /diyActivity/info/<活动ID> 里的 playMethodInfos[].actPlayMethod.componentId，
    再 GET /diyLottery/lotterySafely/<componentId> 领出实际流量券。
    返回激活后的奖品名；失败返回空串。
    """
    m = re.search(r"/diy-client/(\d+)", str(use_url or ""))
    if not m:
        return ""
    act_id = m.group(1)
    headers = api_headers(use_url)
    try:
        r = s.get(f"{BASE}/qwhdhub/diyActivity/info/{act_id}", headers=headers, timeout=30)
        info = r.json()
    except Exception as e:  # noqa: BLE001
        log.debug("激活奖查询活动失败: %s", e)
        return ""
    if str(info.get("code")) != "SUCCESS":
        return ""
    data = info.get("data") if isinstance(info.get("data"), dict) else {}
    comp = ""
    for pm in (data.get("playMethodInfos") or []):
        if not isinstance(pm, dict):
            continue
        apm = pm.get("actPlayMethod") if isinstance(pm.get("actPlayMethod"), dict) else {}
        comp = str(apm.get("componentId") or "")
        if comp:
            break
    if not comp:
        return ""
    try:
        r = s.get(f"{BASE}/qwhdhub/diyLottery/lotterySafely/{comp}", headers=headers, timeout=30)
        res = r.json()
    except Exception as e:  # noqa: BLE001
        log.debug("激活奖抽奖失败: %s", e)
        return ""
    if str(res.get("code")) != "SUCCESS":
        return ""
    for item in (res.get("data") or []):
        if isinstance(item, dict) and item.get("prizeName"):
            return str(item.get("prizeName") or "")
    return ""


def claim_task_awards(s: requests.Session, referer: str, status_data: dict,
                      account: str = "") -> list[str]:
    """领取所有已达标的连签/累计签到奖励（库存紧张领不到属正常）。

    结果行附带奖品名：优先用服务端返回的 prizeName，其次按任务 ID 从活动数据反查。
    真正领到（code=SUCCESS）的写进到账台账；失败/已领不记，避免污染战报。
    """
    # 任务ID -> 奖品名（各池信息详略不一，只登记非空名称，避免空值抢先占位）
    names = {}
    pools = [status_data.get("taskAwardChance") or [],
             status_data.get("accumulateTaskInfo") or [],
             status_data.get("myTaskInfo") or [],
             status_data.get("fullmarkTask") or []]
    for pool in pools:
        if isinstance(pool, dict):
            pool = [pool]
        for t in pool:
            if not isinstance(t, dict):
                continue
            tid = str(t.get("id") or "").strip()
            if not tid or names.get(tid):
                continue
            prize = t.get("prize") if isinstance(t.get("prize"), dict) else {}
            name = prize.get("name") or t.get("lotteryText") or t.get("prizeAlertText") or ""
            if name:
                names[tid] = name

    results = []
    for tid, label in claimable_award_ids(status_data):
        r = s.post(f"{API_MARK}/mark31/taskAward/{tid}", json={}, headers=api_headers(referer), timeout=30)
        resp = r.json()
        # status 为 None 时回落到 code（实测领奖成功响应 status 可能为空）
        status_text = resp.get("status") or resp.get("code") or "?"
        won = ((resp.get("data") or {}).get("prizeName")
               if isinstance(resp.get("data"), dict) else None)
        use_url = ((resp.get("data") or {}).get("useUrl")
                   if isinstance(resp.get("data"), dict) else "") or ""
        name = won or names.get(tid) or ""
        line = f"{label}任务{tid}" + (f"（{name}）" if name else "") + f": {status_text} {resp.get('msg')}"
        if resp.get("code") == "SUCCESS" and name and "需激活" in name and use_url:
            activated = activate_sign_prize(s, use_url)
            if activated:
                name = activated
                line += f" → 已激活（{activated}）"
            else:
                line += " → 激活失败"
        results.append(line)
        if resp.get("code") == "SUCCESS" and name:
            try:
                record_award(account, "累计签到", name, url=use_url)
            except Exception as e:
                log.debug("领奖台账写入失败: %s", e)
        time.sleep(random.uniform(1, 2))
    return results


def parse_prize(mark_result: dict) -> str:
    """从 domark 响应里提取奖品描述。"""
    prize = (mark_result.get("data") or {}).get("markPrize")
    if not prize:
        return ""
    parts = [prize.get("name") or ""]
    if prize.get("prizeValue"):
        parts.append(f"{prize['prizeValue']}{'MB' if prize.get('prizeCategory') == 'FLOW' else '元'}")
    return " ".join(p for p in parts if p)


def prize_flow_mb(mark_result: dict) -> float:
    """奖品里的流量折算成 MB；话费券不算流量（与控制台统计口径一致）。"""
    prize = (mark_result.get("data") or {}).get("markPrize") or {}
    if prize.get("prizeCategory") != "FLOW":
        return 0.0
    try:
        return float(prize.get("prizeValue") or 0)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- 会话持久化

# 活动会话 cookie 的实测寿命（2026-11-20：04:22:27 建立 → 06:22:39 服务端
# 返回 GOTO_LOGIN，准时失效）。保守取 2 小时，实际使用时会再探活确认。
SESSION_LIFE_HOURS = 2.0


def activity_session_file(cfg: Config) -> Path:
    """按账号隔离会话文件——不同号的券各记各的，不能共用。"""
    tag = (cfg.phone or cfg.activity_id or "default")[-4:]
    return app_base() / "gui_data" / f"seckill_session_{tag}.json"


def save_activity_session(s: requests.Session, referer: str, cfg: Config = None) -> None:
    """把活动会话 cookie 存到磁盘。

    实测（2026-11-20）：仅注入 QWHD_SESSION_TOKEN cookie、不带 app_token、
    也不重新登录，就能正常调用 markSeckill 全部接口（含 redeem）。
    因此把这个 cookie 留到 12 点用，秒杀就完全不依赖 app_token 的 30 分钟寿命。

    ⚠️ **会话寿命实测只有 2 小时**（04:22:27 建立 → 06:22:39 服务端返回
    `GOTO_LOGIN`，准时失效）。所以「早上签到一次管到中午」不成立——
    要覆盖 12:00 开抢，必须在 **10:00 之后**再签到一次。

    注意：会话按账号隔离存文件，否则 4167 会误用 3239 的会话去抢券。

    ⚠️ 同一个 cookie 再次保存（秒杀等待期的心跳）时**只更新 cookie，不刷新
    at/expires_at**：会话是建立后 2 小时硬过期，请求延长不了它。早先每次保存
    都重算 expires_at，面板上的剩余寿命就随心跳越涨越多，实际 12:15 已死却
    显示还能用到下午。只有换到新 cookie（重新登录）才重新起算。
    """
    try:
        cks = {c.name: c.value for c in s.cookies if c.name.endswith("SESSION_TOKEN")}
        if not cks:
            return
        path = activity_session_file(cfg) if cfg else (
            app_base() / "gui_data" / "seckill_session.json")
        old = load_json(path, {})
        if old.get("cookie") == cks and old.get("at"):
            at = old["at"]
            expires = old.get("expires_at") or (
                datetime.fromisoformat(at) + timedelta(hours=SESSION_LIFE_HOURS)
            ).isoformat(timespec="seconds")
        else:
            now = datetime.now()
            at = now.isoformat(timespec="seconds")
            expires = (now + timedelta(hours=SESSION_LIFE_HOURS)).isoformat(timespec="seconds")
        atomic_write_json(path, {"cookie": cks, "referer": referer,
                                 "phone": (cfg.phone if cfg else ""),
                                 "at": at, "expires_at": expires})
        left = (datetime.fromisoformat(expires) - datetime.now()).total_seconds() / 60
        log.info("活动会话已保存（%s），剩余约 %.0f 分钟，供秒杀复用", path.name, max(left, 0))
    except Exception as e:
        log.warning("保存活动会话失败: %s", e)


def session_expired(cfg: Config, now: datetime = None) -> bool:
    """已保存的活动会话是否已过期（超过实测的 2 小时寿命）。

    返回 True 表示不可用，需要重新登录建立会话。
    """
    path = activity_session_file(cfg)
    if not path.exists():
        return True
    try:
        o = json.loads(path.read_text(encoding="utf-8"))
        exp = o.get("expires_at")
        if exp:
            return datetime.fromisoformat(exp) <= (now or datetime.now())
        # 没有 expires_at（早期版本）→ 用 at + 寿命推算
        at = datetime.fromisoformat(o["at"])
        return at + timedelta(hours=SESSION_LIFE_HOURS) <= (now or datetime.now())
    except Exception:
        return True


# ---------------------------------------------------------------- 通知

def notify(cfg: Config, title: str, detail: str):
    # 批量运行（run_all）时每个号都会走到这里：签到、秒杀、周三活动全复用本函数，
    # 一次跑下来能推十几条，最后 run_all 还会再发一条汇总战报。
    # 交给 run_all 统一发（战报 / 失败 / 凭证过期），子脚本这里一律静默；
    # 单独运行某个脚本时 CMCC_NOTIFY_BATCH 未设，通知照常。
    if os.environ.get("CMCC_NOTIFY_BATCH"):
        return False
    return _common_notify(
        title,
        detail,
        bark_url=getattr(cfg, "bark_url", "") or "",
        serverchan_sendkey=getattr(cfg, "serverchan_sendkey", "") or "",
        pushplus_token=getattr(cfg, "pushplus_token", "") or "",
    )


# ---------------------------------------------------------------- 主流程

def run(cfg: Config, dry_run: bool, claim: bool, tasks: bool = False, games: bool = False,
        login_only: bool = False, lingxi: bool = False, bill26: bool = False) -> int:
    today = datetime.now().strftime("%Y%m%d")

    # 重建会话的兜底：第一次失败若是会话问题，重建后再试一次
    for attempt in (1, 2):
        try:
            s, referer = exchange_session(cfg)
            status_data = query_markstatus(s, referer)
            break
        except PermissionError as e:
            if attempt == 2:
                raise
            log.warning("会话异常(%s)，重建后重试", e)

    userinfo = status_data.get("userinfo") or {}
    acc = userinfo.get("accumulateTimes", "?")
    signed_today = any(
        d.get("date") == today and d.get("status") == "1"
        for d in status_data.get("markstatus") or []
    )
    log.info("当前累计签到 %s 天，今日%s", acc, "已签" if signed_today else "未签")

    # 结构化结果：控制台据此取数，不再正则解析上面那行中文日志
    res = {"plat": "qwhd", "token": "ok", "sign_days": acc,
           "today_signed": bool(signed_today), "flow_mb": 0.0,
           "last_reward": "", "dry_run": bool(dry_run)}

    # 保存活动会话 cookie：实测仅凭该 cookie 即可调用 markSeckill 接口，
    # 不依赖 app_token。有了它，12 点秒杀不必重新登录。
    save_activity_session(s, referer, cfg)

    # 仅登录模式：会话已建立成功，jwt 已由 exchange_session 写回缓存。
    # 用于定时保活——票据有效期内多跑几次，失败即代表该重新抓包。
    if login_only:
        log.info("仅登录模式：会话正常（不执行签到与后续动作）")
        res["login_only"] = True
        emit_result(res)
        return 0

    lines = []
    task_counter = {"done": 0}  # AI豆任务 + 拓展活动真实完成数
    if signed_today:
        lines.append(f"今日已签到（累计 {acc} 天），无需操作")
    elif dry_run:
        lines.append(f"[dry-run] 今日未签，累计 {acc} 天")
    else:
        result = do_mark(s, referer, today)
        code, msg, status = result.get("code"), result.get("msg", ""), result.get("status", "")
        log.info("domark 响应: code=%s status=%s msg=%s", code, status, msg)
        # HAVE_MARKED 是服务端幂等保护（实测重复签到返回该码），视为已签成功
        if code == "SUCCESS" or "已签" in msg or status == "HAVE_MARKED":
            prize = parse_prize(result)
            # 重新查询拿最新累计天数
            try:
                new_data = query_markstatus(s, referer)
                acc = (new_data.get("userinfo") or {}).get("accumulateTimes", acc)
            except Exception as exc:
                _swallow("sign.mark_status", exc)
            res["today_signed"] = True
            res["sign_days"] = acc
            if status == "HAVE_MARKED":
                lines.append(f"今日已签到过（服务端幂等），累计 {acc} 天")
            else:
                lines.append(f"签到成功！累计 {acc} 天")
                # 幂等命中时不重复计流量，否则同一天会累加两次
                res["flow_mb"] = prize_flow_mb(result)
                res["last_reward"] = prize
                if prize:
                    lines.append(f"获得奖品: {prize}")
                    record_award(getattr(cfg, "phone", "") or "", "每日签到", prize)
                elif status == "PRIZE_NO_CONFIG":
                    lines.append("今日无单日奖品（奖励按累计签到门槛发放）")
        else:
            detail = f"签到失败: {code} / {status} / {msg}"
            notify(cfg, "移动签到失败", f"{detail}\n手机尾号 {cfg.phone[-4:]}")
            log.error(detail)
            res["error"] = detail
            emit_result(res)
            return 1

    if claim and not dry_run:
        try:
            latest = query_markstatus(s, referer)
            if not claimable_award_ids(latest):
                log.info("[领奖] 当前无可领取的连签任务")
            for line in claim_task_awards(s, referer, latest,
                                          account=getattr(cfg, "phone", "") or ""):
                log.info("[领奖] %s", line)
                lines.append(f"[领奖] {line}")
        except Exception as e:
            lines.append(f"[领奖] 尝试失败: {e}")

    # 拓展活动（可选模块 cmcc_extra.py，缺失时静默跳过）
    if tasks or games:
        try:
            import cmcc_extra
        except ImportError:
            lines.append("[拓展] 未找到 cmcc_extra.py，已跳过")
        else:
            if tasks:
                try:
                    line = cmcc_extra.run_mark_tasks(s, referer, cfg, dry_run, task_counter)
                    log.info("[AI豆任务] %s", line)
                    lines.append(f"[AI豆任务] {line}")
                except Exception as e:
                    lines.append(f"[AI豆任务] 失败: {e}")
            if games:
                try:
                    for line in cmcc_extra.run_games(cfg, dry_run, task_counter):
                        log.info("[拓展活动] %s", line)
                        lines.append(f"[拓展] {line}")
                except Exception as e:
                    lines.append(f"[拓展活动] 失败: {e}")

    # 灵犀福利官每日打卡：卡片 token 每天变，拿不到就只记一行，不影响主签到。
    # --games 默认带上；也可以单独 --lingxi。
    if games or lingxi:
        try:
            import cmcc_lingxi
        except ImportError:
            if lingxi:
                lines.append("[灵犀] 未找到 cmcc_lingxi.py，已跳过")
        else:
            try:
                for line in cmcc_lingxi.run_lingxi(cfg, dry_run, s=s, referer=referer):
                    log.info("[灵犀] %s", line)
                    lines.append(f"[灵犀] {line}")
            except Exception as e:
                lines.append(f"[灵犀] 失败: {e}")

    # 2026 年度通信人设（hlwyxhdhub bill26）：用独立的 HLWHD 会话抽完当天券数。
    # --games 默认带上；也可以单独 --bill26。失败只记一行，不影响主签到。
    if games or bill26:
        try:
            import cmcc_bill26
        except ImportError:
            if bill26:
                lines.append("[年度人设] 未找到 cmcc_bill26.py，已跳过")
        else:
            try:
                for line in cmcc_bill26.run(cfg, dry_run):
                    log.info("[年度人设] %s", line)
                    lines.append(f"[年度人设] {line}")
            except Exception as e:
                lines.append(f"[年度人设] 失败: {e}")

    res["tasks"] = 0 if dry_run else int(task_counter["done"])
    summary = "\n".join(lines)
    log.info("\n%s", summary)
    if not dry_run:
        notify(cfg, "移动签到通知", f"{summary}\n手机尾号 {cfg.phone[-4:]}")
    emit_result(res)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="中国移动 App 签到自动脚本")
    parser.add_argument("--config", default="config.json", help="配置文件路径（默认 config.json）")
    parser.add_argument("--dry-run", action="store_true", help="只查询状态，不执行签到")
    parser.add_argument("--claim", action="store_true", help="签到后尝试领取连签奖励")
    parser.add_argument("--tasks", action="store_true",
                        help="顺带完成签到页 AI豆任务（需 cmcc_extra.py）")
    parser.add_argument("--games", action="store_true",
                        help="跑拓展活动：周六游戏中心/追剧/抽话费页的打卡+任务+抽奖（需 cmcc_extra.py；默认带灵犀福利官与年度通信人设）")
    parser.add_argument("--lingxi", action="store_true",
                        help="跑灵犀福利官每日打卡（--games 默认已带；需 cmcc_lingxi.py）")
    parser.add_argument("--bill26", action="store_true",
                        help="跑 2026年度通信人设抽奖（--games 默认已带；需 cmcc_bill26.py）")
    parser.add_argument("--delay", type=int, default=0, metavar="N", help="启动前随机延迟 0~N 秒")
    parser.add_argument("--login-only", action="store_true",
                        help="只建立会话并续期 jwt，不签到（用于定时保活）")
    parser.add_argument("--debug", action="store_true", help="失败时打印完整调用栈")
    args = parser.parse_args()

    setup_utf8()  # 必须在 basicConfig 之前，保证 stderr 用 UTF-8 输出
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.delay > 0:
        wait = random.uniform(0, args.delay)
        log.info("随机延迟 %.0f 秒后开始...", wait)
        time.sleep(wait)

    cfg = Config(args.config)
    if err := cfg.validate():
        log.error("%s\n参考 config.example.json 填写，或设置对应环境变量", err)
        return 1

    try:
        return run(cfg, dry_run=args.dry_run, claim=args.claim,
                   tasks=args.tasks, games=args.games, login_only=args.login_only,
                   lingxi=args.lingxi, bill26=args.bill26)
    except Exception as e:
        # 默认只打一行人话，不刷一屏 traceback；--debug 才输出完整调用栈
        if args.debug:
            log.exception("执行失败: %s", e)
        else:
            log.error("执行失败: %s", e)
        if not args.dry_run and not args.login_only:
            notify(cfg, "移动签到异常", f"{e}\n手机尾号 {cfg.phone[-4:] if cfg.phone else '????'}")
        emit_result({"plat": "qwhd",
                     "token": "expired" if "appTokenLogin" in str(e) else "error",
                     "error": str(e)[:200]})
        return 1


if __name__ == "__main__":
    sys.exit(main())
