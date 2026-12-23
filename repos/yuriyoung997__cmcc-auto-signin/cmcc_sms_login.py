"""中国移动 App 短信验证码登录 + 福建 BASS 换票（2026-12-23 实测打通）。

链路依据 docs/reverse/SIGNATURE_CHAIN_FINDINGS.md 第 8.17 节：
  · sendMsgLoginNew（明文手机号）下发短信
  · uamthreenetworklogin/login（RSA 加密手机号 + 验证码）返回 App 票据
    （Set-Cookie：JSESSIONID / UID / ticketID，与 HAR 里的 app_token 同格式）
  · 登录成功后的新鲜窗口内，用这张 app_token 换 BASS Bearer：
    openidAndUnionidCreate → getBigNetToken → loginByHangYan

边界：
  · 只刷新已有且带 `device` / `xk` 的账号配置，不创建新账号、不改设备指纹与 xk；
  · 验证码只在内存中使用，不写入磁盘、不写日志；发送码 / 登录对象不落盘；
  · BASS 换票窗口很短（实测 +12 分钟仍可用，+2.5 小时已关），
    `refreshSession` 不延长它；过期后需重新短信登录；
  · 写入配置前先实测（app_token 走 refreshSession、BASS 走 index_info），失败不覆盖。
"""
from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import random
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Mapping

import requests
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from cmcc_session import (
    DEVICE_REQUIRED,
    LegacyTLSAdapter,
    XK_RE,
    XS_SALT,
    _decode_response,
    aes_cbc_b64,
    build_refresh_body,
    device_profile_from_dict,
    jsessionid_of,
    md5_hex,
    refresh_app_session,
)

HOST = "https://client.app.coc.10086.cn"
SEND_PATH = "/biz-orange/LN/uamrandcode/sendMsgLoginNew"
LOGIN_PATH = "/biz-orange/LN/uamthreenetworklogin/login"
OPENID_PATH = "/biz-orange/MPCA/account/openidAndUnionidCreate"
BIGNET_PATH = "/leadeon-abilityopen-biz/BN/obtainToken/getBigNetToken"
BASS_LOGIN_URL = "https://wap.fj.10086.cn/bass-applet-authServer/auth/loginByHangYan"

BASS_APP_ID = "3998516324156551"  # 福建「天天大转盘」小程序 appId
BASS_SOURCE_ID = "028002"
BASS_URL = "https://3998516324156551.h5app.10086.cn/index.html#pages/index/index"
BASS_LOGIN_APP_ID = 26
BASS_REFERER = "https://wap.fj.10086.cn/bass-cultivateGameServer/"

PHONE_RE = re.compile(r"^1\d{10}$")
CODE_RE = re.compile(r"^\d{4,8}$")

# libjni.so `rsa_s` 里的 RSA-1024 公钥（模数 N + 指数 E=65537）。
# 明文 = "leadeon" + 手机号 + YYYYMMDDHHMMSS，PKCS#1 v1.5，密文 128B → base64 172 字符。
RSA_N_HEX = (
    "968e9acf9e59b4e2e1bb24266ee39043788a45f788ecdc5c971f4964c3267cf20"
    "afd3b7f029b68a9a9b65d77d0306b8319df0c174f3dd82ef3894a6c38e23634f"
    "6095a81901ad7e6650911c0910f12c7de50a6fcee3ae3563cc5985c46a965db2"
    "af49e94f69b62f67ff3d5c0f79782572375e5f8b44aa43c0ca6d48e8a969beb"
)
RSA_E = 65537

# 与 HAR 实测成功的请求同构的顶层字段默认值；设备字段由账号配置覆盖。
_TOP_DEFAULTS: dict[str, Any] = {
    "sv": "26.5",
    "nt": "3",
    "packageName": "cn.10086.app",
    "prov": "591",
    "t": "",
    "sn": "iPhone18,2",
    "city": "0596",
    "appKey": "00000160",
    "sp": "1320x2868",
    "en": "0",
    "componentVersion": "1.0.0",
    "xc": "B2000",
    "componentID": "BI2021SI000024",
    "ak": "F5AA34B89513F0D087CA0EF11A3277469DC74905",
    "cv": "12.5.9",
    "sb": "apple",
    "baseFrameVersion": "1.0.0",
    "st": 2,
}
_TOP_DEVICE_KEYS = ("sv", "nt", "t", "sn", "imei", "ctid", "ak", "sp", "en", "cid", "xc", "sb")


def _now_stamp(now: float | None = None) -> str:
    return time.strftime("%Y%m%d%H%M%S", time.localtime(now))


def _mask_phone(phone: str) -> str:
    if len(phone) >= 7:
        return f"{phone[:3]}****{phone[-4:]}"
    return "****"


def encrypt_phone(phone: str, now: float | None = None) -> str:
    """复刻 Algo.Encrypt：base64(RSA_PKCS1v15("leadeon"+手机号+时间戳))，172 字符。"""
    if not PHONE_RE.fullmatch(str(phone)):
        raise ValueError("手机号格式不正确")
    plain = ("leadeon" + phone + _now_stamp(now)).encode("utf-8")
    pub = rsa.RSAPublicNumbers(RSA_E, int(RSA_N_HEX, 16)).public_key()
    ct = pub.encrypt(plain, padding.PKCS1v15())
    return base64.b64encode(ct).decode("ascii")


def _require_account(cfg: Mapping[str, Any]) -> tuple[dict, str]:
    """取出设备指纹与 xk；缺任何一项都拒绝（短信登录不用于首次录设备）。"""
    xk = str(cfg.get("xk") or "")
    if not XK_RE.fullmatch(xk):
        raise ValueError("配置缺少有效 xk（请先用 HAR 导入一次设备）")
    # 短信登录按账号自身设备指纹发起，不借用共享 _device.json（避免用错设备）
    device = device_profile_from_dict(cfg.get("device"),
                                      str((cfg.get("device") or {}).get("ua") or ""))
    missing = [k for k in DEVICE_REQUIRED if not device.get(k)]
    if missing:
        raise ValueError(f"配置缺少设备指纹 {','.join(missing)}（请先用 HAR 导入）")
    return device, xk


def _top_body(cfg: Mapping[str, Any], device: Mapping[str, Any]) -> dict:
    body: dict[str, Any] = dict(_TOP_DEFAULTS)
    for k in _TOP_DEVICE_KEYS:
        val = device.get(k)
        if val not in (None, ""):
            body[k] = str(val)
    if cfg.get("province_code"):
        body["prov"] = str(cfg["province_code"])
    if cfg.get("city_code"):
        body["city"] = str(cfg["city_code"])
    if cfg.get("app_version_code"):
        body["cv"] = str(cfg["app_version_code"])
    body["xk"] = str(cfg.get("xk") or "")
    body.pop("ua", None)
    return body


def _decode_text(text: str) -> str:
    stripped = (text or "").strip()
    if not stripped:
        return ""
    if stripped[0] in "{[":
        return stripped
    return _decode_response(stripped)


def _parse_coc_response(text: str) -> dict:
    """解析 COC 网关响应（首块 16B 噪声，定位 retDesc 开始解码）。"""
    dec = _decode_text(text)
    i = dec.find('"retDesc"')
    if i < 0:
        m = re.search(r'"retDesc"\s*:\s*"([^"]*)"', dec)
        return {"retDesc": m.group(1)} if m else {}
    try:
        return json.JSONDecoder().raw_decode("{" + dec[i:])[0]
    except (ValueError, TypeError):
        return {}


def _ret_desc(text: str) -> str:
    m = re.search(r'"retDesc"\s*:\s*"([^"]*)"', _decode_text(text))
    if m:
        return m.group(1)
    return _parse_coc_response(text).get("retDesc", "") or ""


def _post_coc(path: str, body: dict, cfg: Mapping[str, Any], device: Mapping[str, Any],
              *, cookie: str = "", timeout: int = 20) -> tuple[int, dict, requests.Response]:
    """向 client.app.coc.10086.cn 发一条 x-qen=2 的 AES-CBC 签名请求。"""
    url = HOST + path
    xk = str(cfg.get("xk") or "")
    plain = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    ts = str(int(time.time() * 1000))
    nonce = str(random.randint(10000000, 99999999))
    token = aes_cbc_b64(f"{xk}_{path}_{ts}_{nonce}")
    js = jsessionid_of(cookie)
    headers = {
        "Host": "client.app.coc.10086.cn",
        "Accept": "*/*",
        "Accept-Encoding": "deflate",
        "Content-Type": "application/Json",
        "User-Agent": str(device.get("ua") or ""),
        "Connection": "keep-alive",
        "x-qen": "2",
        "x-time": ts,
        "x-nonce": nonce,
        "x-token": token,
        "x-sign": md5_hex(f"{token}_{ts}_{nonce}_{js}"),
        "xs": md5_hex(f"{url}_{plain}_{XS_SALT}"),
    }
    if cookie:
        headers["Cookie"] = cookie
    session = requests.Session()
    session.trust_env = False
    session.mount("https://", LegacyTLSAdapter())
    resp = session.post(url, data=aes_cbc_b64(plain), headers=headers, timeout=timeout,
                        allow_redirects=False)
    return resp.status_code, _parse_coc_response(resp.text), resp


def send_sms_code(cfg: Mapping[str, Any], phone: str | None = None, *,
                  timeout: int = 20) -> dict:
    """下发短信验证码（sendMsgLoginNew，cellNum 为明文 11 位手机号）。"""
    phone = str(phone or cfg.get("phone") or "")
    if not PHONE_RE.fullmatch(phone):
        return {"ok": False, "msg": "手机号格式不正确", "status": 0}
    try:
        device, _ = _require_account(cfg)
    except ValueError as exc:
        return {"ok": False, "msg": str(exc), "status": 0}
    body = _top_body(cfg, device)
    body["reqBody"] = {"cellNum": phone}
    try:
        status, parsed, resp = _post_coc(SEND_PATH, body, cfg, device, timeout=timeout)
    except requests.RequestException as exc:
        return {"ok": False, "msg": f"网络异常: {type(exc).__name__}", "status": 0}
    desc = parsed.get("retDesc") or ("HTTP %d" % status)
    # 实测发送接口成功响应里是小写 success（与登录接口的 retDesc=SUCCESS 不同）
    raw = _decode_text(resp.text).lower() if status == 200 else ""
    ok = status == 200 and (desc.lower() == "success" or "success" in raw)
    return {"ok": ok, "msg": desc, "status": status}


def build_login_reqbody(cfg: Mapping[str, Any], phone: str, code: str, *,
                        now: float | None = None) -> dict:
    """构造登录请求的 reqBody（cellNum 用 RSA 加密、imei 与设备指纹同源）。"""
    if not PHONE_RE.fullmatch(str(phone)):
        raise ValueError("手机号格式不正确")
    if not CODE_RE.fullmatch(str(code)):
        raise ValueError("验证码格式不正确")
    device, _ = _require_account(cfg)
    return {
        "cellNum": encrypt_phone(phone, now),
        "verifyCode": str(code),
        "imei": str(device.get("imei") or ""),
        "sendSmsFlag": "0",
    }


def sms_login(cfg: Mapping[str, Any], phone: str, code: str, *,
              now: float | None = None, timeout: int = 20) -> dict:
    """短信验证码登录并返回新的 app_token（Set-Cookie），不修改配置、不落盘。"""
    try:
        device, _ = _require_account(cfg)
        req_body = build_login_reqbody(cfg, phone, code, now=now)
    except ValueError as exc:
        return {"ok": False, "msg": str(exc), "status": 0, "app_token": ""}
    body = _top_body(cfg, device)
    body["reqBody"] = req_body
    try:
        status, parsed, resp = _post_coc(LOGIN_PATH, body, cfg, device, timeout=timeout)
    except requests.RequestException as exc:
        return {"ok": False, "msg": f"网络异常: {type(exc).__name__}", "status": 0,
                "app_token": ""}
    desc = parsed.get("retDesc") or ("HTTP %d" % status)
    cookie = resp.headers.get("Set-Cookie", "") if status == 200 else ""
    ok = status == 200 and desc == "SUCCESS" and bool(jsessionid_of(cookie))
    if status == 200 and desc == "SUCCESS" and not ok:
        desc = "登录成功但响应缺少 Set-Cookie"
    return {"ok": ok, "msg": desc, "status": status, "app_token": cookie if ok else ""}


def _signed_post(cfg: Mapping[str, Any], path: str, req_body: dict, *, phone: str,
                 app_token: str, device: Mapping[str, Any], timeout: int = 20) -> dict:
    """COC 域带 Cookie 的签名调用（换 BASS 票用），复用 build_refresh_body 外壳。"""
    ck = {**cfg, "phone": phone, "app_token": app_token, "device": dict(device)}
    body = build_refresh_body(ck, device)
    body["reqBody"] = req_body
    try:
        status, parsed, _ = _post_coc(path, body, ck, device, cookie=app_token,
                                      timeout=timeout)
    except requests.RequestException as exc:
        return {"ok": False, "msg": f"网络异常: {type(exc).__name__}", "status": 0,
                "retDesc": "", "rspBody": {}}
    desc = parsed.get("retDesc") or ("HTTP %d" % status)
    rsp = parsed.get("rspBody")
    if not isinstance(rsp, dict):
        rsp = {}
    return {"ok": status == 200 and desc == "SUCCESS", "msg": desc, "status": status,
            "retDesc": desc, "rspBody": rsp}


def fetch_bass_bearer(cfg: Mapping[str, Any], phone: str, app_token: str, *,
                      timeout: int = 20) -> dict:
    """用刚登录得到的新鲜 app_token 换福建 BASS Bearer（仅新鲜窗口内有效）。"""
    if not PHONE_RE.fullmatch(str(phone)):
        return {"ok": False, "msg": "手机号格式不正确", "bearer_token": ""}
    if not jsessionid_of(app_token):
        return {"ok": False, "msg": "缺少 JSESSIONID", "bearer_token": ""}
    try:
        device, _ = _require_account(cfg)
    except ValueError as exc:
        return {"ok": False, "msg": str(exc), "bearer_token": ""}
    r1 = _signed_post(cfg, OPENID_PATH,
                      {"cellNum": phone, "appId": BASS_APP_ID},
                      phone=phone, app_token=app_token, device=device, timeout=timeout)
    if not r1["ok"]:
        return {"ok": False, "msg": f"openidAndUnionidCreate: {r1['msg']}",
                "bearer_token": ""}
    openid = str(r1["rspBody"].get("openId") or "")
    if not openid:
        return {"ok": False, "msg": "openidAndUnionidCreate 未返回 openId",
                "bearer_token": ""}
    r2 = _signed_post(cfg, BIGNET_PATH,
                      {"sourceid": BASS_SOURCE_ID, "appId": BASS_APP_ID,
                       "url": BASS_URL, "cellNum": phone},
                      phone=phone, app_token=app_token, device=device, timeout=timeout)
    if not r2["ok"]:
        return {"ok": False, "msg": f"getBigNetToken: {r2['msg']}", "bearer_token": ""}
    sso = str(r2["rspBody"].get("token") or "")
    if not sso:
        return {"ok": False, "msg": "getBigNetToken 未返回 token", "bearer_token": ""}

    session = requests.Session()
    session.trust_env = False
    try:
        resp = session.post(
            BASS_LOGIN_URL,
            json={"appId": BASS_LOGIN_APP_ID, "timestamp": int(time.time() * 1000),
                  "openId": openid, "token": sso},
            timeout=timeout,
            headers={"User-Agent": str(device.get("ua") or ""),
                     "Content-Type": "application/json", "Referer": BASS_REFERER},
        )
        data = resp.json() or {}
    except (requests.RequestException, ValueError) as exc:
        return {"ok": False, "msg": f"loginByHangYan 网络异常: {type(exc).__name__}",
                "bearer_token": ""}
    body = data.get("data") if isinstance(data, dict) else None
    bearer = str((body or {}).get("token") or "")
    ok = (resp.status_code == 200 and str(data.get("code")) == "0000"
          and bool(data.get("success")) and bool(bearer))
    if not ok:
        return {"ok": False, "msg": f"loginByHangYan 失败: code={data.get('code')}",
                "bearer_token": ""}
    return {"ok": True, "msg": "SUCCESS", "status": resp.status_code,
            "bearer_token": bearer}


def _backup(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M")
    base = path.with_name(f"{path.name}.bak-smslogin-{stamp}")
    candidate = base
    n = 1
    while candidate.exists():
        candidate = path.with_name(f"{base.name}-{n}")
        n += 1
    shutil.copy2(path, candidate)
    return candidate


def read_config(path: str | os.PathLike) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save_app_token(path: str | os.PathLike, app_token: str, phone: str, *,
                   xk: str = "", device: Mapping[str, Any] | None = None,
                   timeout: int = 20) -> dict:
    """实测 refreshSession 通过后备份并写入 app_token（只更新已有配置）。"""
    import common

    p = Path(path)
    token = str(app_token or "").strip()
    if not PHONE_RE.fullmatch(str(phone)):
        raise ValueError("手机号格式不正确")
    if not jsessionid_of(token):
        raise ValueError("app_token 缺少 JSESSIONID")
    if not p.exists():
        raise FileNotFoundError(f"配置不存在：{p}")
    cur = read_config(p)
    if str(cur.get("phone") or "") != str(phone):
        raise ValueError("手机号与配置不匹配")
    if not XK_RE.fullmatch(str(xk or cur.get("xk") or "")):
        raise ValueError("配置缺少有效 xk")
    if not (device or cur.get("device")):
        raise ValueError("配置缺少设备指纹（请先用 HAR 导入）")
    probe = {**cur, "app_token": token}
    if xk:
        probe["xk"] = str(xk)
    if device:
        probe["device"] = dict(device)
    res = refresh_app_session(probe, timeout=timeout)
    if not res.get("ok"):
        return {"ok": False, "msg": res.get("msg") or "refreshSession 失败"}
    backup = _backup(p)

    def merge(current: dict) -> None:
        if str(current.get("phone") or "") != str(phone):
            raise ValueError("配置在写入前被改动")
        current["app_token"] = token
        if xk:
            current["xk"] = str(xk)
        if device:
            current["device"] = dict(device)

    common.update_json(str(p), merge, indent=2)
    return {"ok": True, "msg": "SUCCESS", "backup": str(backup)}


def verify_bass_bearer(bearer_token: str, phone: str, *, timeout: int = 20) -> dict:
    """用只读 index_info 验票；返回号码尾号供归属确认。"""
    from har_import import _masked_phone_of_bearer, _verify_bass

    token = str(bearer_token or "").strip()
    if not token:
        return {"ok": False, "msg": "缺少 bearer_token"}
    try:
        masked = _masked_phone_of_bearer(token, timeout=timeout)
    except TypeError:
        masked = _masked_phone_of_bearer(token)
    if not masked:
        return {"ok": False, "msg": "BASS Bearer 未通过只读查询"}
    if str(phone)[-4:] != str(masked)[-4:] or str(phone)[:3] != str(masked)[:3]:
        return {"ok": False, "msg": "BASS Bearer 归属号码不匹配"}
    try:
        _verify_bass({"bearer_token": token, "phone": str(phone)})
    except Exception as exc:
        return {"ok": False, "msg": f"BASS 验票失败: {type(exc).__name__}"}
    return {"ok": True, "msg": "SUCCESS", "masked_phone": str(masked)}


def save_bass_bearer(path: str | os.PathLike, bearer_token: str, phone: str, *,
                     verify: bool = True, timeout: int = 20) -> dict:
    """验票通过后备份并写入福建 BASS bearer_token（只更新已有配置）。"""
    import common

    p = Path(path)
    token = str(bearer_token or "").strip()
    if not PHONE_RE.fullmatch(str(phone)):
        raise ValueError("手机号格式不正确")
    if not token:
        raise ValueError("缺少 bearer_token")
    if not p.exists():
        raise FileNotFoundError(f"配置不存在：{p}")
    cur = read_config(p)
    if str(cur.get("phone") or "") != str(phone):
        raise ValueError("手机号与配置不匹配")
    if verify:
        v = verify_bass_bearer(token, phone, timeout=timeout)
        if not v.get("ok"):
            return {"ok": False, "msg": v.get("msg") or "BASS 验票失败"}
    backup = _backup(p)

    def merge(current: dict) -> None:
        if str(current.get("phone") or "") != str(phone):
            raise ValueError("配置在写入前被改动")
        current["bearer_token"] = token

    common.update_json(str(p), merge, indent=2)
    return {"ok": True, "msg": "SUCCESS", "backup": str(backup)}


def _default_fj_path(cfg_path: Path) -> Path | None:
    candidate = cfg_path.parent.parent / "configs_fj" / cfg_path.name
    return candidate if candidate.exists() else None


def _cmd_main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="中国移动 App 短信验证码登录 + 福建 BASS 自动换票（验证码不落盘）")
    ap.add_argument("--config", required=True, help="账号配置 JSON（如 configs/3239.json）")
    ap.add_argument("--phone", default="", help="手机号（默认读配置）")
    ap.add_argument("--send", action="store_true", help="下发短信验证码")
    ap.add_argument("--login", action="store_true", help="用验证码登录（配合 --code）")
    ap.add_argument("--code", default="", help="短信验证码（不传则交互式无回显输入）")
    ap.add_argument("--save", action="store_true", help="验票通过后写入账号配置（自动备份）")
    ap.add_argument("--bass-config", default="", help="福建 BASS 配置（默认自动找 configs_fj/<同名>）")
    ap.add_argument("--no-bass", action="store_true", help="登录后不换 BASS Bearer")
    ap.add_argument("--timeout", type=int, default=20)
    args = ap.parse_args(argv)

    path = Path(args.config)
    cfg = read_config(path)
    phone = str(args.phone or cfg.get("phone") or "")
    if not PHONE_RE.fullmatch(phone):
        print("手机号格式不正确（需 11 位）")
        return 2
    masked = _mask_phone(phone)

    if args.send:
        res = send_sms_code(cfg, phone, timeout=args.timeout)
        print(f"[sms-send] {masked} HTTP {res.get('status')} ok={res.get('ok')} {res.get('msg')}")
        if not res.get("ok"):
            return 1
    if not args.login:
        return 0

    code = args.code or getpass.getpass("短信验证码（不回显）: ")
    code = code.strip()
    login = sms_login(cfg, phone, code, timeout=args.timeout)
    print(f"[sms-login] {masked} HTTP {login.get('status')} ok={login.get('ok')} {login.get('msg')}")
    if not login.get("ok"):
        return 1
    token = login["app_token"]

    bass_res = None
    if not args.no_bass:
        # 必须趁新鲜窗口立刻换，晚几分钟窗口就可能关闭
        bass_res = fetch_bass_bearer(cfg, phone, token, timeout=args.timeout)
        print(f"[bass-exchange] ok={bass_res.get('ok')} {bass_res.get('msg')}")

    if args.save:
        try:
            saved = save_app_token(path, token, phone, timeout=args.timeout)
        except (OSError, ValueError) as exc:
            print(f"[save-app-token] 失败：{exc}")
            return 1
        print(f"[save-app-token] ok={saved.get('ok')} {saved.get('msg')}")
        if not saved.get("ok"):
            return 1
        if bass_res and bass_res.get("ok"):
            fj_path = Path(args.bass_config) if args.bass_config else _default_fj_path(path)
            if fj_path and fj_path.exists():
                try:
                    saved2 = save_bass_bearer(fj_path, bass_res["bearer_token"], phone,
                                              timeout=args.timeout)
                    print(f"[save-bass] {fj_path.name} ok={saved2.get('ok')} {saved2.get('msg')}")
                    if not saved2.get("ok"):
                        return 1
                except (OSError, ValueError) as exc:
                    print(f"[save-bass] 失败：{exc}")
                    return 1
            else:
                print("[save-bass] 未找到福建 BASS 配置，已跳过（app_token 已保存）")
    return 0


def main(argv: list[str] | None = None) -> int:
    from common import setup_utf8
    setup_utf8()
    return _cmd_main(argv)


if __name__ == "__main__":
    sys.exit(main())
