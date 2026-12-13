#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
yidong/common.py — 中国移动签到公共基础设施
=============================================

核心特性：全自动 JWT 管理
--------------------------
每次签到前 cmcc_sign.py 调用 auto_refresh_token(cfg)，该函数按以下顺序刷新
app_token，全程无需人工干预：

  1. 读缓存 JWT（.cmcc_jwt_{phone[-4:]}.json），向 appTokenLogin 发 jwtToken 续期；
     JWT 凭证链从第一次成功登录算起，30 天内持续有效。
  2. JWT 续期失败则调 cmcc_session.mint_cookie() 现签一张新会话（需本地 profile
     或 cfg.session_template），再走 appTokenLogin。
  3. 两者均失败才返回 False（此时 app_token 已真正过期，需重新抓包）。
  4. 成功后把新 app_token 写回 config.json，后续脚本直接读到最新值。

VPS 直连配置说明
-----------------
Telegram 通知使用 proxies={"http": None, "https": None} 强制直连，绕过系统代理；
cmcc_session.mint_cookie() 也设 trust_env=False，同样直连运营商接口。
若 VPS 出口 IP 被运营商网关限制，建议保持 app_token + JWT 凭证链，减少 autoLogin 频率。

缓存文件（脚本同目录，以手机尾四位隔离多账号）：
  .cmcc_jwt_{tail}.json     JWT + first_seen
  awards.json               奖品流水
  settings.json             全局推送配置（可选）
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

import requests

log = logging.getLogger("cmcc.common")

VERSION = "1.0.0-yidong"

# JWT 缓存有效期（秒）
_JWT_TTL = 30 * 86400


# ══════════════════════════════════════════════════════════════════
# 路径 / 原子写 / JSON 读
# ══════════════════════════════════════════════════════════════════

def app_base() -> Path:
    """返回本文件（common.py）所在目录。"""
    return Path(__file__).resolve().parent


def atomic_write_json(path: Path, data) -> None:
    """原子写 JSON：先落临时文件再 os.replace，并发进程不会读到空文件或半截内容。"""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        tmp = None
    except Exception:
        with contextlib.suppress(OSError):
            if tmp:
                os.unlink(tmp)
        raise


def load_json(path: Path, default=None):
    """读取 JSON 文件；任何异常（文件不存在、格式错误）均返回 default。"""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


# ══════════════════════════════════════════════════════════════════
# JWT 缓存读写
# ══════════════════════════════════════════════════════════════════

def _jwt_path(cfg) -> Path:
    tail = re.sub(r"\D", "", str(getattr(cfg, "phone", "") or ""))[-4:] or "0000"
    return app_base() / f".cmcc_jwt_{tail}.json"


def load_jwt(cfg) -> tuple[str, float] | None:
    """读取缓存 JWT。返回 (jwt_str, first_seen) 或 None（无缓存/已过期/号码不符）。"""
    try:
        data = load_json(_jwt_path(cfg))
        if not data:
            return None
        if str(data.get("phone") or "") != str(getattr(cfg, "phone", "") or ""):
            return None
        saved_at = float(data.get("saved_at") or 0)
        if time.time() - saved_at > _JWT_TTL:
            log.debug("JWT 缓存已超 30 天，丢弃")
            return None
        jwt = str(data.get("jwt") or "")
        if not jwt:
            return None
        first_seen = float(data.get("first_seen") or saved_at)
        return jwt, first_seen
    except Exception as e:
        _swallow("load_jwt", e)
        return None


def save_jwt(cfg, jwt: str) -> None:
    """持久化 JWT；first_seen 只在首次写入时设定，后续续期不重置（凭证链起点）。"""
    if not jwt:
        return
    try:
        path = _jwt_path(cfg)
        first_seen = time.time()
        old = load_json(path)
        phone = str(getattr(cfg, "phone", "") or "")
        if old and str(old.get("phone") or "") == phone and old.get("first_seen"):
            first_seen = float(old["first_seen"])
        atomic_write_json(path, {
            "jwt":        jwt,
            "phone":      phone,
            "first_seen": first_seen,
            "saved_at":   time.time(),
        })
        log.debug("JWT 已缓存（凭证链已 %.1f 天）", (time.time() - first_seen) / 86400)
    except Exception as e:
        _swallow("save_jwt", e)


# ══════════════════════════════════════════════════════════════════
# 全自动 JWT 刷新  ← 本文件最重要的函数
# ══════════════════════════════════════════════════════════════════

def auto_refresh_token(cfg) -> bool:
    """在 cmcc_sign.exchange_session() 之前调用，确保 cfg.app_token 是活跃会话。

    刷新流程
    --------
    1. 尝试用缓存 JWT 向 appTokenLogin 续期（jwtToken 续期，不消耗 autoLogin 配额）。
       成功：把新 JWT 写缓存，把新 app_token 写回 config.json，返回 True。

    2. JWT 续期失败则调 cmcc_session.mint_cookie() 现签一张新会话（autoLogin），
       再向 appTokenLogin 换票。
       成功：同上写缓存 + 回写 config.json，返回 True。
       现签被风控静默：记日志，跳过（不要反复触发 autoLogin）。

    3. 两者均失败返回 False，调用方应推送「需要重新抓包」告警。

    参数
    ----
    cfg : Config 对象（需有 app_token / phone / province_code / city_code /
                       carrier_operator / app_version_code / config_path 属性）
          也接受带同名属性的任意对象。
    """
    import random

    phone = str(getattr(cfg, "phone", "") or "")
    if not phone:
        log.warning("auto_refresh_token: cfg 缺少 phone，跳过")
        return False

    # 拉取 SSO 登录入口（appTokenLogin 的实际 URL 由 SSO 重定向给出）
    # 这里复用 cmcc_sign 的会话建立逻辑：只做 token 预热，不走完整 exchange_session
    login_url, base_body = _resolve_login_url(cfg)
    if not login_url:
        log.warning("auto_refresh_token: 无法获取 loginUrl，跳过刷新")
        return False

    # ── 步骤 1：JWT 续期 ──────────────────────────────────────────
    cached = load_jwt(cfg)
    if cached:
        jwt_str, first_seen = cached
        log.info("尝试 JWT 续期（凭证链已 %.1f 天）", (time.time() - first_seen) / 86400)
        resp = _post_app_token_login(login_url, base_body, jwt_token=jwt_str, token="")
        if resp.get("code") == "SUCCESS":
            data = resp.get("data") or {}
            new_jwt = data.get("jwt")
            new_cookie = _extract_cookie(resp)
            if new_jwt:
                save_jwt(cfg, new_jwt)
            if new_cookie:
                cfg.app_token = new_cookie
                _write_back_config(cfg, new_cookie)
                log.info("JWT 续期成功，app_token 已更新")
                return True
            # code SUCCESS 但没有 cookie——用原有 app_token 继续
            log.info("JWT 续期成功，沿用当前 app_token")
            return True
        else:
            log.info("JWT 续期失败（%s %s），回落 autoLogin",
                     resp.get("code"), resp.get("msg") or "")

    # ── 步骤 2：autoLogin 现签 + appTokenLogin ────────────────────
    fresh_cookie = _mint_fresh_cookie(cfg)
    if fresh_cookie is None:
        # mint_cookie 明确返回 None（风控静默或无 profile）
        log.warning("auto_refresh_token: autoLogin 现签跳过/失败，无法刷新 token")
        return False

    log.info("用 autoLogin 现签会话重试 appTokenLogin")
    resp2 = _post_app_token_login(login_url, base_body, jwt_token=None, token=fresh_cookie)
    if resp2.get("code") == "SUCCESS":
        data2 = resp2.get("data") or {}
        new_jwt2 = data2.get("jwt")
        new_cookie2 = _extract_cookie(resp2)
        if new_jwt2:
            save_jwt(cfg, new_jwt2)
        active_token = new_cookie2 or fresh_cookie
        cfg.app_token = active_token
        _write_back_config(cfg, active_token)
        log.info("autoLogin + appTokenLogin 成功，app_token 已更新")
        return True

    log.error("auto_refresh_token: JWT 续期与 autoLogin 均失败，需重新抓包。"
              "appTokenLogin 返回: %s %s", resp2.get("code"), resp2.get("msg") or "")
    return False


# ---- 内部辅助 -------------------------------------------------------

def _resolve_login_url(cfg) -> tuple[str, dict]:
    """访问 SSO 入口页，从 JS 里提取 loginPath，构造 appTokenLogin URL 与基础 body。

    失败返回 ("", {})，调用方跳过刷新。
    """
    import random
    try:
        from cmcc_sign import BASE, SSO_LOGIN, USER_AGENT, LegacyTLSAdapter  # type: ignore
    except ImportError:
        # cmcc_sign 尚未存在时降级：用已知固定 URL（适用单元测试场景）
        log.debug("cmcc_sign 未找到，_resolve_login_url 返回空")
        return "", {}

    act_url = getattr(cfg, "act_url", None) or ""
    s = requests.Session()
    s.trust_env = False
    s.mount("https://", LegacyTLSAdapter())
    s.headers.update({"user-agent": USER_AGENT, "accept-language": "zh-CN,zh-Hans;q=0.9"})
    try:
        r = s.get(SSO_LOGIN, params={"dlwmh": "true", "actUrl": act_url}, timeout=30)
        r.raise_for_status()
    except Exception as e:
        _swallow("resolve_login_url.get", e)
        return "", {}

    m = re.search(r"loginPath\s*=\s*'([^']+)'", r.text)
    if not m:
        log.warning("SSO 页面未返回 loginPath")
        return "", {}

    login_url = BASE + "/qwhdsso" + m.group(1)
    phone = str(getattr(cfg, "phone", "") or "")
    base_body = {
        "provinceCode":    getattr(cfg, "province_code", "731"),
        "cityCode":        getattr(cfg, "city_code", "0731"),
        "userCheckId":     format(int(re.sub(r"\D", "", phone) or 0), "x"),
        "carrierOperator": getattr(cfg, "carrier_operator", "002"),
        "appVersionCode":  getattr(cfg, "app_version_code", "12.5.2"),
        "took":            random.randint(120, 900),
    }
    return login_url, base_body


def _post_app_token_login(login_url: str, base_body: dict,
                           jwt_token: str | None, token: str) -> dict:
    """向 appTokenLogin 端点 POST，返回响应 dict（失败返回 {}）。"""
    try:
        from cmcc_sign import LegacyTLSAdapter, USER_AGENT  # type: ignore
        s = requests.Session()
        s.trust_env = False
        s.mount("https://", LegacyTLSAdapter())
        s.headers.update({"user-agent": USER_AGENT,
                           "accept-language": "zh-CN,zh-Hans;q=0.9"})
        body = {**base_body, "jwtToken": jwt_token, "token": token or ""}
        r = s.post(login_url, json=body, timeout=30)
        return r.json()
    except Exception as e:
        _swallow("post_app_token_login", e)
        return {}


def _mint_fresh_cookie(cfg) -> str | None:
    """调 cmcc_session.mint_cookie() 现签，返回 cookie 字符串或 None。"""
    try:
        import cmcc_session  # type: ignore
    except ImportError:
        log.info("cmcc_session 模块未找到，无法自动现签")
        return None

    phone = str(getattr(cfg, "phone", "") or "")
    profile = None
    try:
        profile = cmcc_session.load_profile(phone[-4:])
    except SystemExit:
        pass

    if profile is None:
        tpl = getattr(cfg, "session_template", None) or {}
        if tpl:
            profile = {
                "url":      "https://client.app.coc.10086.cn" + cmcc_session.REFRESH_PATH,
                "cookie":   "",
                "template": tpl,
                "xk":       tpl.get("xk", ""),
                "phone":    phone,
            }

    if not profile:
        log.info("无会话 profile，无法 autoLogin（先用 cmcc_session.py --har 存入 profile）")
        return None

    result = cmcc_session.mint_cookie(profile)
    if not result:
        err = getattr(cmcc_session, "LAST_ERROR", {})
        log.warning("autoLogin 现签失败: %s %s",
                    err.get("retCode", ""), err.get("retDesc", ""))
    return result


def _extract_cookie(resp: dict) -> str:
    """从 appTokenLogin 响应的 data 里提取活跃会话 cookie（若有）。"""
    data = resp.get("data") or {}
    # 某些版本 SSO 把新 cookie 放在 data.url 重定向里，这里只取直接字段
    return str(data.get("cookie") or data.get("token") or "")


def _write_back_config(cfg, new_token: str) -> bool:
    """把新 app_token 回写 config.json，防止下次运行仍用旧 token。"""
    if not new_token:
        return False
    config_path = str(getattr(cfg, "config_path", "") or "")
    if not config_path:
        return False
    p = Path(config_path)
    if not p.exists():
        return False
    try:
        data = load_json(p, {})
        if str(data.get("phone") or "") != str(getattr(cfg, "phone", "") or ""):
            log.warning("config.json 手机号与当前账号不符，跳过回写")
            return False
        data["app_token"] = new_token
        atomic_write_json(p, data)
        log.debug("app_token 已回写 %s", p.name)
        return True
    except Exception as e:
        _swallow("write_back_config", e)
        return False


# ══════════════════════════════════════════════════════════════════
# 全局设置 / 兼容垫片
# ══════════════════════════════════════════════════════════════════

def load_global_settings() -> dict:
    """读取全局推送设置。优先级：环境变量 > settings.json（脚本同目录）。"""
    settings: dict = {}
    settings_path = app_base() / "settings.json"
    if settings_path.exists():
        settings = load_json(settings_path) or {}

    for env_key, cfg_key in [
        ("CMCC_BARK_URL",           "bark_url"),
        ("CMCC_SERVERCHAN_SENDKEY", "serverchan_sendkey"),
        ("CMCC_PUSHPLUS_TOKEN",     "pushplus_token"),
        ("TG_BOT_TOKEN",            "tg_bot_token"),
        ("TG_USER_ID",              "tg_user_id"),
    ]:
        v = os.environ.get(env_key, "").strip()
        if v:
            settings[cfg_key] = v
    return settings


def setup_utf8() -> None:
    """兼容垫片：青龙 Python 默认 UTF-8，空函数保持接口兼容。"""
    pass


# ══════════════════════════════════════════════════════════════════
# 安全
# ══════════════════════════════════════════════════════════════════

def assert_safe_url(url: str, allowed_hosts: set | None = None) -> None:
    """SSRF 防护：只允许 https，拒绝内网 / 回环地址。"""
    import ipaddress
    from urllib.parse import urlsplit

    _LOCAL_HOSTNAMES = {
        "localhost", "localhost.localdomain", "ip6-localhost",
        "metadata.google.internal", "instance-data",
    }
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValueError(f"仅允许 https 协议: {url!r}")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise ValueError(f"URL 缺少主机名: {url!r}")
    if host in _LOCAL_HOSTNAMES:
        raise ValueError(f"拒绝访问内网主机名: {host}")
    if allowed_hosts is not None and host not in allowed_hosts:
        raise ValueError(f"主机 {host!r} 不在白名单内")
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise ValueError(f"拒绝访问非公网地址: {ip}")
    except ValueError as exc:
        if "拒绝" in str(exc):
            raise


def _swallow(tag: str, exc: Exception | None) -> None:
    """吞掉异常并记 DEBUG 日志，用于非关键路径。"""
    if exc is not None:
        log.debug("[%s] 忽略异常: %s", tag, exc)


# ══════════════════════════════════════════════════════════════════
# 通知（4 通道）
# ══════════════════════════════════════════════════════════════════

def notify(cfg_or_dict, title: str, detail: str) -> None:
    """统一推送：Telegram / Bark / Server酱 / PushPlus。

    cfg_or_dict 可以是 Config 对象、dict 或 None。
    配置读取顺序：cfg 属性 > 环境变量 > settings.json。
    """
    gs = load_global_settings()

    def _get(key: str) -> str:
        v = ""
        if cfg_or_dict is not None:
            if isinstance(cfg_or_dict, dict):
                v = cfg_or_dict.get(key) or ""
            else:
                v = getattr(cfg_or_dict, key, "") or ""
        return (str(v) or str(gs.get(key) or "")).strip()

    tg_token = _get("tg_bot_token")
    tg_uid   = _get("tg_user_id")
    bark_url = _get("bark_url")
    sendkey  = _get("serverchan_sendkey")
    pushplus = _get("pushplus_token")

    # ── Telegram（VPS 直连，proxies 强制绕过系统代理，重试 3 次）──────
    if tg_token and tg_uid:
        text = f"{title}\n\n{detail}"
        for attempt in range(1, 4):
            try:
                r = requests.post(
                    f"https://api.telegram.org/bot{tg_token}/sendMessage",
                    json={"chat_id": tg_uid, "text": text,
                          "disable_web_page_preview": True},
                    timeout=20,
                    proxies={"http": None, "https": None},  # 强制直连
                )
                resp = r.json()
                if resp.get("ok"):
                    log.info("[通知] Telegram 推送成功")
                    break
                log.warning("[通知] Telegram 失败: %s %s",
                            resp.get("error_code"), resp.get("description"))
                break  # API 层面错误（token/uid 有误），无需重试
            except Exception as e:
                log.warning("[通知] Telegram 第 %d 次异常: %s", attempt, e)
                if attempt == 3:
                    log.error("[通知] Telegram 推送最终失败: %s", e)

    s = requests.Session()
    s.trust_env = False

    # ── Bark（POST JSON）────────────────────────────────────────────
    if bark_url:
        try:
            assert_safe_url(bark_url)
            body = detail[:3800] + "\n…（已截断）" if len(detail) > 3800 else detail
            r = s.post(bark_url, json={"title": title, "body": body}, timeout=15)
            log.info("[通知] Bark %s", r.status_code)
        except ValueError as e:
            log.warning("[通知] bark_url 校验失败: %s", e)
        except Exception as e:
            _swallow("notify.bark", e)

    # ── Server酱（POST form）────────────────────────────────────────
    if sendkey:
        if re.fullmatch(r"[0-9A-Za-z_-]+", sendkey):
            try:
                s.post(f"https://sctapi.ftqq.com/{sendkey}.send",
                       data={"title": title, "desp": detail}, timeout=15)
                log.info("[通知] Server酱推送成功")
            except Exception as e:
                _swallow("notify.serverchan", e)
        else:
            log.warning("[通知] serverchan_sendkey 含非法字符，已跳过")

    # ── PushPlus（POST JSON）────────────────────────────────────────
    if pushplus:
        try:
            r = s.post(
                "https://www.pushplus.plus/send",
                json={"token": pushplus, "title": title,
                      "content": detail, "template": "txt"},
                timeout=15,
            )
            d = r.json()
            if d.get("code") == 200:
                log.info("[通知] PushPlus 推送成功")
            else:
                log.warning("[通知] PushPlus 失败: %s", d.get("msg"))
        except Exception as e:
            _swallow("notify.pushplus", e)


# ══════════════════════════════════════════════════════════════════
# 奖品分类与记录
# ══════════════════════════════════════════════════════════════════

_PAY_WORDS = ("充值", "消费", "订购", "开通", "购买", "付费",
              "满减", "到账", "需激活", "首充", "助力", "邀请")


def classify_award(name: str) -> dict:
    """分析奖品名称，返回 {kind, size_mb, need_recharge}。

    kind 取值：``"flow"`` / ``"fee"`` / ``"coupon"`` / ``"other"``
    size_mb    流量类折算 MB（非流量为 0）
    need_recharge 是否需要充值/满足条件才生效
    """
    need_recharge = any(w in name for w in _PAY_WORDS)

    flow_m = re.search(r"(\d+(?:\.\d+)?)\s*(GB|MB|G|M)", name, re.IGNORECASE)
    if flow_m:
        val = float(flow_m.group(1))
        unit = flow_m.group(2).upper()
        mb = int(val * 1024) if unit in ("GB", "G") else int(val)
        return {"kind": "flow", "size_mb": mb, "need_recharge": need_recharge}

    if re.search(r"\d+\s*元|话费|现金", name):
        return {"kind": "fee", "size_mb": 0, "need_recharge": need_recharge}

    if any(w in name for w in ("折扣", "优惠", "券", "立减")):
        return {"kind": "coupon", "size_mb": 0, "need_recharge": need_recharge}

    return {"kind": "other", "size_mb": 0, "need_recharge": need_recharge}


def record_award(phone: str, source: str, name: str, **extra) -> None:
    """把奖品记入 awards.json；同号同奖品同分钟内去重，不写「谢谢参与」之类的无奖结果。"""
    if not name or any(kw in name for kw in ("谢谢参与", "未中奖", "暂无")):
        return

    awards_path = app_base() / "awards.json"
    info = classify_award(name)
    entry = {
        "at":             time.strftime("%Y-%m-%d %H:%M"),
        "account":        (phone or "")[-4:] or "????",
        "source":         source,
        "name":           name,
        "kind":           info["kind"],
        "size_mb":        info["size_mb"],
        "need_recharge":  info["need_recharge"],
        **extra,
    }

    try:
        awards = load_json(awards_path, [])
        if not isinstance(awards, list):
            awards = []
        dup_key = (entry["at"], entry["account"], name)
        if not any(
            (r.get("at"), r.get("account"), r.get("name")) == dup_key
            for r in awards[-50:]
        ):
            awards.append(entry)
            atomic_write_json(awards_path, awards)
    except Exception as e:
        _swallow("record_award", e)
