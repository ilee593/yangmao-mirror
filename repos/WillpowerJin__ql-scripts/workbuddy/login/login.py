#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WorkBuddy 短信验证码登录（方式 A）

Ubuntu / Linux 上没有 WorkBuddy 桌面端，直接走官方插件登录接口，
由服务端下发明文 accessToken / refreshToken，不碰加密信封、不用抓包。

用法：
  python3 login.py                        # 交互式：输手机号 → 收验证码 → 输出凭据
  python3 login.py 13800000000            # 指定手机号
  python3 login.py 13800000000 123456     # 指定手机号 + 验证码（跳过发码等待）
  python3 login.py --verify               # 登录后用 RT 试刷新一次，确认可用
  python3 login.py --print-env            # 额外打印可直接粘贴的环境变量行

流程：
  1. POST /v2/plugin/login/send-sms   发短信验证码（有效期约 300 秒）
  2. POST /v2/plugin/login/token      手机号 + 验证码换 AT / RT
  3. 本地校验 JWT 结构（typ / iss / exp），坏凭据不落盘
  4. 可选 POST /v2/plugin/auth/token/refresh 验证 RT 能换新 AT

输出：
  终端打印凭据摘要（不含 token 原文），凭据写入本目录 credentials.json（0600，已 gitignore）
  用 --print-env 或直接看 credentials.json 拿明文 token 填环境变量

依赖：requests
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

try:
    import requests
except ImportError as exc:
    print(f"❌ 缺少依赖（{exc}）：pip install requests")
    sys.exit(1)

SCRIPT_DIR = Path(__file__).resolve().parent
CRED_FILE = SCRIPT_DIR / "credentials.json"

CST = timezone(timedelta(hours=8), name="UTC+8")

BASE = "https://www.workbuddy.cn"
SEND_SMS_URL = f"{BASE}/v2/plugin/login/send-sms"
LOGIN_URL = f"{BASE}/v2/plugin/login/token"
REFRESH_URL = "https://copilot.tencent.com/v2/plugin/auth/token/refresh"

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)

# 国内版签发域白名单（AT/RT 的 iss 必须是其中之一）
ALLOWED_ISSUERS = {
    "https://www.codebuddy.cn/auth/realms/copilot",
    "https://www.workbuddy.cn/auth/realms/copilot",
    "https://copilot.tencent.com/auth/realms/copilot",
}

REQUEST_TIMEOUT = 25


def ui_print(msg: str = "") -> None:
    print(msg, flush=True)


def mask_token(token: str) -> str:
    if not token:
        return "(空)"
    if len(token) <= 12:
        return f"{token[:3]}***"
    return f"{token[:6]}...{token[-4:]}（{len(token)} 位）"


def mask_phone(phone: str) -> str:
    if len(phone) == 11:
        return f"{phone[:3]}****{phone[-4:]}"
    if len(phone) > 4:
        return f"{phone[:2]}***{phone[-2:]}"
    return "***"


def headers() -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "Origin": BASE,
        "Referer": f"{BASE}/",
        "User-Agent": UA,
    }


# ============================================================
# JWT 解析与校验
# ============================================================

def decode_jwt(token: str) -> dict[str, Any]:
    """解析 JWT payload；失败返回空 dict。"""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return {}
        payload = parts[1].replace("-", "+").replace("_", "/")
        payload += "=" * ((4 - len(payload) % 4) % 4)
        return json.loads(base64.b64decode(payload).decode("utf-8"))
    except Exception:
        return {}


def token_report(token: str) -> dict[str, Any]:
    """凭据结构摘要（不含原文）。"""
    token = str(token or "").strip()
    payload = decode_jwt(token)
    return {
        "length": len(token),
        "jwt": bool(token.startswith("eyJ") and token.count(".") == 2),
        "typ": str(payload.get("typ") or ""),
        "iss": str(payload.get("iss") or ""),
        "exp": payload.get("exp"),
        "sub": str(payload.get("sub") or ""),
        "preferred_username": str(payload.get("preferred_username") or ""),
    }


def validate_credentials(at: str, rt: str) -> list[str]:
    """校验 AT/RT 结构，返回错误列表（空 = 通过）。"""
    errors: list[str] = []
    for name, token, expected_typ in (("AT", at, "Bearer"), ("RT", rt, "Offline")):
        report = token_report(token)
        if not report["jwt"]:
            errors.append(
                f"{name} 不是 eyJ 开头的三段式 JWT（长度 {report['length']}）；"
                "接口返回了错误字段或被截断"
            )
            continue
        if report["typ"] and report["typ"] != expected_typ:
            errors.append(f"{name} 的 typ={report['typ']}（应为 {expected_typ}）；AT/RT 可能写反")
        if report["iss"] and report["iss"] not in ALLOWED_ISSUERS:
            errors.append(f"{name} 的签发域是 {report['iss'][:100]}，不是已知国内 WorkBuddy 签发域")
    return errors


def fmt_exp(exp: Any) -> str:
    try:
        return datetime.fromtimestamp(int(exp), CST).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return "?"


# ============================================================
# 接口
# ============================================================

def send_sms(phone: str) -> tuple[bool, str]:
    """发送短信验证码。返回 (是否成功, 提示)。"""
    ui_print(f"[2/5] 发送短信验证码到 {mask_phone(phone)} ...")
    try:
        resp = requests.post(
            SEND_SMS_URL, headers=headers(), json={"phone": phone}, timeout=REQUEST_TIMEOUT
        )
        body = resp.json()
    except requests.RequestException as exc:
        ui_print(f"  ⚠️ 发送请求异常：{type(exc).__name__}: {str(exc)[:100]}")
        return False, str(exc)[:100]
    except ValueError:
        ui_print(f"  ⚠️ 响应不是 JSON（HTTP {resp.status_code}）：{resp.text[:120]}")
        return False, f"HTTP {resp.status_code}"

    if body.get("code") == 0:
        expires = (body.get("data") or {}).get("expires_in", 300)
        ui_print(f"  ✅ 验证码已发送（有效期 {expires} 秒）")
        return True, ""

    msg = str(body.get("msg") or "未知错误")
    ui_print(f"  ❌ 发送失败：{msg}")
    low = msg.lower()
    if "keycloak spi" in low or "status=400" in low:
        ui_print("  💡 手机号可能格式有误，或该号码暂不支持短信登录")
    elif "频繁" in msg or "frequent" in low or "too many" in low:
        ui_print("  💡 发送过于频繁，请稍后再试")
    return False, msg


def login(phone: str, sms_code: str) -> Optional[dict[str, Any]]:
    """手机号 + 验证码换 AT/RT，成功返回 dict。"""
    ui_print("[3/5] 提交登录...")
    try:
        resp = requests.post(
            LOGIN_URL,
            headers=headers(),
            json={"login_method": "phone", "phone": phone, "sms_code": sms_code},
            timeout=REQUEST_TIMEOUT,
        )
        body = resp.json()
    except requests.RequestException as exc:
        ui_print(f"  ❌ 登录请求异常：{type(exc).__name__}: {str(exc)[:100]}")
        return None
    except ValueError:
        ui_print(f"  ❌ 响应不是 JSON（HTTP {resp.status_code}）：{resp.text[:120]}")
        return None

    if body.get("code") != 0:
        msg = str(body.get("msg") or "未知错误")
        ui_print(f"  ❌ 登录失败：{msg}")
        low = msg.lower()
        if "code" in low or "验证码" in msg or "expire" in low:
            ui_print("  💡 验证码可能已过期或输入有误，请重新发送后尽快输入")
        elif "invalid_phone" in low:
            ui_print("  💡 手机号格式不被接受")
        return None

    data = body.get("data") or {}
    at = data.get("accessToken") or data.get("access_token") or ""
    rt = data.get("refreshToken") or data.get("refresh_token") or ""
    if not at or not rt:
        ui_print(f"  ❌ 响应缺少 accessToken / refreshToken：{json.dumps(data, ensure_ascii=False)[:200]}")
        return None
    ui_print("  ✅ 登录成功")
    return {"phone": phone, "accessToken": at, "refreshToken": rt, "raw": data}


def verify_rt(rt: str, at: str = "") -> tuple[bool, str, str]:
    """用 RT 调一次刷新接口，返回 (成功, 新 AT, 新 RT)。"""
    ui_print("[5/5] 验证刷新令牌...")
    req_headers = {
        "X-Refresh-Token": rt,
        "X-Auth-Refresh-Source": "plugin",
        "Content-Type": "application/json",
    }
    at = str(at or "").strip()
    if at:
        req_headers["Authorization"] = f"Bearer {at}"
        uid = str(decode_jwt(at).get("sub") or "").strip()
        if uid:
            req_headers["X-User-Id"] = uid
    try:
        resp = requests.post(
            REFRESH_URL, headers=req_headers, json={}, timeout=REQUEST_TIMEOUT
        )
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        ui_print(f"  ⚠️ 刷新验证异常：{type(exc).__name__}: {str(exc)[:100]}")
        return False, "", ""

    inner = body.get("data") or {}
    if body.get("code") == 0 and inner.get("accessToken"):
        ui_print("  ✅ 刷新令牌可用（已成功换发新 AT）")
        return True, inner["accessToken"], inner.get("refreshToken") or rt
    ui_print(f"  ⚠️ 刷新验证未通过：{str(body.get('msg') or '')[:100]}")
    return False, "", ""


# ============================================================
# 落盘
# ============================================================

def save_credentials(entry: dict[str, Any]) -> Path:
    """写入 credentials.json（0600），同手机号覆盖。"""
    records: list[dict[str, Any]] = []
    if CRED_FILE.is_file():
        try:
            loaded = json.loads(CRED_FILE.read_text(encoding="utf-8"))
            records = loaded if isinstance(loaded, list) else [loaded]
        except Exception:
            records = []
    records = [r for r in records if isinstance(r, dict) and r.get("phone") != entry["phone"]]
    records.append(entry)
    CRED_FILE.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        CRED_FILE.chmod(0o600)
    except Exception:
        pass
    return CRED_FILE


def env_line(at: str, uid: str, name: str, phone: str) -> str:
    """拼成 WORKBUDDY_ACCOUNTS 可直接粘贴的一行（daily.py 只用 token + uid）。"""
    return f"{name or phone}#{at}#{uid}"


# ============================================================
# 入口
# ============================================================

def main() -> int:
    parser = argparse.ArgumentParser(description="WorkBuddy 短信验证码登录（方式 A）")
    parser.add_argument("phone", nargs="?", default="", help="手机号（11 位）")
    parser.add_argument("sms_code", nargs="?", default=None, help="短信验证码（给了就跳过发码）")
    parser.add_argument("--verify", action="store_true", help="登录后用 RT 试刷新一次")
    parser.add_argument("--name", default="", help="账号备注，写进环境变量行")
    parser.add_argument("--print-env", action="store_true", help="打印含明文 token 的环境变量行")
    args = parser.parse_args()

    ui_print("╔══════════════════════════════════════════════╗")
    ui_print("║ 🔐 WorkBuddy 短信验证码登录（方式 A）         ║")
    ui_print("║ 手机号 → 验证码 → 拿到 AT/RT，不用装客户端    ║")
    ui_print("╚══════════════════════════════════════════════╝")

    phone = args.phone or input("📱 请输入手机号: ").strip()
    if not re.fullmatch(r"1\d{10}", phone):
        ui_print("❌ 手机号格式不正确（应为 11 位，1 开头）")
        return 1

    ui_print("[1/5] 准备登录...")
    ui_print(f"  ✅ 目标：{BASE}")

    sms_code = args.sms_code
    if not sms_code:
        ok, _ = send_sms(phone)
        if not ok:
            return 1
        sms_code = input("  📱 请输入收到的验证码: ").strip()
        if not sms_code:
            ui_print("❌ 验证码不能为空")
            return 1
    else:
        ui_print("[2/5] 使用命令行提供的验证码")

    result = login(phone, sms_code)
    if not result:
        ui_print("\n❌ 登录失败")
        return 1

    at, rt = result["accessToken"], result["refreshToken"]

    ui_print("[4/5] 校验凭据结构...")
    errors = validate_credentials(at, rt)
    if errors:
        for error in errors:
            ui_print(f"  ❌ {error}")
        ui_print("  ⛔ 未写入 credentials.json；请重新登录")
        return 1
    at_report, rt_report = token_report(at), token_report(rt)
    ui_print(f"  ✅ AT：JWT typ={at_report['typ'] or '?'} 长度={at_report['length']}")
    ui_print(f"  ✅ RT：JWT typ={rt_report['typ'] or '?'} 长度={rt_report['length']}")

    if args.verify:
        ok, new_at, new_rt = verify_rt(rt, at)
        if not ok:
            ui_print("  ⛔ 刷新验证失败，未写入 credentials.json")
            return 1
        at, rt = new_at, new_rt
        errors = validate_credentials(at, rt)
        if errors:
            for error in errors:
                ui_print(f"  ❌ {error}")
            ui_print("  ⛔ 刷新后的凭据结构仍无效，未写入 credentials.json")
            return 1
    else:
        ui_print("[5/5] 完成（未做刷新验证，需要可加 --verify）")

    payload = decode_jwt(at)
    uid = str(payload.get("sub") or "").strip()
    who = str(payload.get("preferred_username") or phone)
    ui_print(f"  ✅ 身份：{mask_phone(who) if re.fullmatch(r'1\d{10}', who) else who}")
    ui_print(f"  ✅ uid：{mask_token(uid) if uid else '(AT 里没有 sub，需从 F12 或客户端确认)'}")
    ui_print(f"  ✅ AT 过期：{fmt_exp(payload.get('exp'))}")

    entry = {
        "name": args.name or "",
        "phone": phone,
        "uid": uid,
        "access_token": at,
        "refresh_token": rt,
        "at_exp": payload.get("exp"),
        "login_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
    }
    path = save_credentials(entry)

    ui_print("\n" + "═" * 60)
    ui_print("✅ 凭据已保存（0600，勿提交仓库）")
    ui_print("═" * 60)
    ui_print(f"📁 {path}")
    ui_print(f"   AT  {mask_token(at)}")
    ui_print(f"   RT  {mask_token(rt)}")
    if args.print_env:
        ui_print("\n—— 可直接粘贴到青龙环境变量（多账号用 & 或换行）——")
        ui_print(f"WORKBUDDY_ACCOUNTS={env_line(at, uid, args.name, phone)}")
        ui_print("（格式：备注#token#uid；refresh_token 已存在 credentials.json，当前 daily.py 不用）")
    else:
        ui_print("\n💡 需要明文 token：加 --print-env 重跑，或直接打开上面的 credentials.json")
    ui_print("═" * 60)
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except KeyboardInterrupt:
        ui_print("\n已取消")
        rc = 130
    sys.stdout.flush()
    sys.stderr.flush()
    sys.exit(rc)
