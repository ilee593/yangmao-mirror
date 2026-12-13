"""China Telecom unified login, Ticket and jt-sign helpers.

This module contains the shared protocol code used by both the telecom
store tasks and the level-rights claim project.  Business-specific code stays
in each project directory.
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Optional

import certifi
import requests
from Crypto.Cipher import AES, DES3, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad, unpad
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context


LOGIN_URL = "https://appgologin.189.cn:9031/login/client/userLoginNormal"
LOGIN_XML_URL = "https://appgologin.189.cn:9031/map/clientXML"
SIGN_BASE = "https://wappark.189.cn/jt-sign"
SIGN_SSO_URL = f"{SIGN_BASE}/ssoHomLogin"

LOGIN_RSA_KEY = """-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDBkLT15ThVgz6/NOl6s8GNPofdWzWbCkWnkaAm7O2LjkM1H7dMvzkiqdxU02jamGRHLX/ZNMCXHnPcW/sDhiFCBN18qFvy8g6VYb9QtroI09e176s+ZCtiv7hbin2cCTj99iUpnEloZm19lwHyo69u5UMiPMpq0/XKBO8lYhN/gwIDAQAB
-----END PUBLIC KEY-----"""

DATA_RSA_KEY = """-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQC+ugG5A8cZ3FqUKDwM57GM4io6JGcStivT8UdGt67PEOihLZTw3P7371+N47PrmsCpnTRzbTgcupKtUv8ImZalYk65dU8rjC/ridwhw9ffW2LBwvkEnDkkKKRi2liWIItDftJVBiWOh17o6gfbPoNrWORcAdcbpk2L+udld5kZNwIDAQAB
-----END PUBLIC KEY-----"""

MALL_RSA_KEY = """-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDIPOHtjs6p4sTlpFvrx+ESsYkEvyT4JB/dcEbU6C8+yclpcmWEvwZFymqlKQq89laSH4IxUsPJHKIOiYAMzNibhED1swzecH5XLKEAJclopJqoO95o8W63Euq6K+AKMzyZt1SEqtZ0mXsN8UPnuN/5aoB3kbPLYpfEwBbhto6yrwIDAQAB
-----END PUBLIC KEY-----"""

DES3_KEY = b"1234567`90koiuyhgtfrdews"
AES_DEFAULT_KEY = b"34d7cb0bcdf07523"
AES_LOGIN_KEY = "telecom_wap_2018"

DEFAULT_UA = (
    "Mozilla/5.0 (Linux; U; Android 12; zh-cn) AppleWebKit/533.1 "
    "(KHTML, like Gecko) Version/5.0 Mobile Safari/533.1"
)
LOGIN_UA = "P216010901"
DEFAULT_TIMEOUT = 15

LogFn = Callable[[str], None]
DebugFn = Callable[[str], None]
StateSaver = Callable[[dict[str, Any]], None]


def _noop_debug(_: str) -> None:
    return None


def mask_phone(phone: str) -> str:
    phone = (phone or "").strip()
    if len(phone) >= 7:
        return f"{phone[:3]}****{phone[-4:]}"
    return phone or "未知"


@dataclass
class Account:
    name: str
    phone: str
    password: str
    android_id: str = ""

    @property
    def label(self) -> str:
        return self.name or mask_phone(self.phone)


def timestamp_str() -> str:
    return datetime.now().strftime("%Y%m%d%H%M%S")


def shift_encode(text: str) -> str:
    """Original client-side character shift (each character +2)."""
    return "".join(chr(ord(ch) + 2) for ch in text)


def response_message(res: Any) -> str:
    if not isinstance(res, dict):
        return ""
    return str(
        res.get("resoultMsg")
        or res.get("msg")
        or res.get("message")
        or res.get("errorMessage")
        or ""
    )


def result_code(res: Any) -> str:
    if not isinstance(res, dict):
        return ""
    for key in ("resoultCode", "code"):
        if key in res and res[key] is not None:
            return str(res[key])
    return ""


def encrypt_des3(text: str) -> str:
    cipher = DES3.new(DES3_KEY, DES3.MODE_CBC, 8 * b"\0")
    return cipher.encrypt(pad(str(text).encode(), 8)).hex()


def decrypt_des3(text: str) -> str:
    cipher = DES3.new(DES3_KEY, DES3.MODE_CBC, 8 * b"\0")
    return unpad(cipher.decrypt(bytes.fromhex(text)), 8).decode()


def encrypt_aes(data: Any, key: Any = AES_DEFAULT_KEY, b64: bool = False) -> str:
    if isinstance(data, (dict, list)):
        data = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    cipher = AES.new(key if isinstance(key, bytes) else key.encode(), AES.MODE_ECB)
    encrypted = cipher.encrypt(pad(str(data).encode(), 16))
    if b64:
        return base64.b64encode(encrypted).decode()
    return encrypted.hex()


def encrypt_rsa(
    data: Any,
    key_type: str = "data",
    out: str = "hex",
    chunk_size: int = 32,
) -> str:
    key_map = {"data": DATA_RSA_KEY, "mall": MALL_RSA_KEY}
    key = RSA.import_key(key_map[key_type])
    cipher = PKCS1_v1_5.new(key)
    if isinstance(data, (dict, list)):
        data = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    text = str(data)
    size = chunk_size if chunk_size > 0 else key.size_in_bytes() - 11
    chunks = [text[i : i + size].encode() for i in range(0, len(text), size)]
    if out == "b64":
        return base64.b64encode(b"".join(cipher.encrypt(chunk) for chunk in chunks)).decode()
    return "".join(cipher.encrypt(chunk).hex() for chunk in chunks)


def encrypt_login_rsa(data: str) -> str:
    cipher = PKCS1_v1_5.new(RSA.import_key(LOGIN_RSA_KEY))
    return base64.b64encode(cipher.encrypt(data.encode())).decode()


class LegacySSLAdapter(HTTPAdapter):
    """Some telecom gateways still require older TLS cipher settings."""

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> Any:
        ctx = create_urllib3_context(ciphers="DEFAULT@SECLEVEL=1:!aNULL:!eNULL:!MD5")
        ctx.check_hostname = False
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


class TelecomClient:
    """Shared client for unified login, Ticket and jt-sign sessions."""

    def __init__(
        self,
        cfg: Any = None,
        *,
        timeout: Optional[int] = None,
        user_agent: Optional[str] = None,
        state_saver: Optional[StateSaver] = None,
        logger: Optional[LogFn] = None,
        debugger: Optional[DebugFn] = None,
        enable_unified_login: bool = True,
    ):
        self.timeout = int(timeout or getattr(cfg, "timeout", DEFAULT_TIMEOUT))
        self.user_agent = user_agent or getattr(cfg, "user_agent", DEFAULT_UA) or DEFAULT_UA
        self.state_saver = state_saver
        self.log = logger or print
        self.debug = debugger or _noop_debug
        self.enable_unified_login = enable_unified_login
        self.session = requests.Session()
        self.session.verify = certifi.where()
        self.session.headers.update({"User-Agent": self.user_agent})
        self.session.mount("https://", LegacySSLAdapter())

    def close(self) -> None:
        self.session.close()

    def api(
        self,
        url: str,
        method: str = "POST",
        *,
        raw: bool = False,
        headers: Optional[dict[str, str]] = None,
        **kwargs: Any,
    ) -> Any:
        request_headers = dict(headers or {})
        for attempt in range(3):
            try:
                resp = self.session.request(
                    method,
                    url,
                    timeout=self.timeout,
                    headers=request_headers,
                    **kwargs,
                )
                if raw:
                    return resp.text
                try:
                    data = resp.json()
                except ValueError:
                    self.debug(f"响应非 JSON: {url} -> {resp.text[:120]}")
                    return {}
                return data if isinstance(data, dict) else {}
            except Exception as exc:
                if attempt < 2:
                    self.debug(f"请求异常，重试 {attempt + 1}/2: {exc}")
                    time.sleep(1.0 * (attempt + 1))
                    continue
                self.log(f"⚠️ 请求异常: {url} -> {exc}")
                return "" if raw else {}
        return "" if raw else {}

    def _save_state(self, state: dict[str, Any]) -> None:
        if self.state_saver:
            self.state_saver(state)

    def _fresh_login(self, account: Account) -> Optional[dict[str, Any]]:
        if not account.android_id:
            self.log(
                f"❌ [{account.name}] 缺少 AndroidID，格式应为 "
                "手机号#服务密码#AndroidID（已有缓存 Token 时可省略）"
            )
            return None

        masked = mask_phone(account.phone)
        self.log(f"📡 [登录] {masked} 正在请求新 Token…")
        timestamp = timestamp_str()
        android_shift = shift_encode(account.android_id)
        body = {
            "headerInfos": {
                "code": "userLoginNormal",
                "timestamp": timestamp,
                "broadAccount": "",
                "broadToken": "",
                "clientType": "#13.1.0#channel38#Xiaomi 22021211RC#",
                "provinceCode": "",
                "shopId": "20002",
                "source": "110003",
                "sourcePassword": "Sid98s",
                "token": "",
                "userLoginName": shift_encode(account.phone),
            },
            "content": {
                "attach": "test",
                "fieldData": {
                    "signSignatureString": "",
                    "loginType": "4",
                    "accountType": "",
                    "loginAuthCipherAsymmertric": encrypt_login_rsa(
                        f"iPhone 14 15.4.{account.android_id[:12]}"
                        f"{account.phone}{timestamp}{account.password}0$$$0."
                    ),
                    "deviceUid": "",
                    "phoneNum": shift_encode(account.phone),
                    "isChinatelecom": "",
                    "systemVersion": "12",
                    "androidId": android_shift,
                    "loginAuthCipher": "",
                    "authentication": shift_encode(account.password),
                },
            },
        }
        res = self.api(LOGIN_URL, json=body, headers={"User-Agent": LOGIN_UA})
        response_data = (res.get("responseData") or {}) if isinstance(res, dict) else {}
        login_data = response_data.get("data") or {}
        login_result = login_data.get("loginSuccessResult")
        if (
            not isinstance(login_result, dict)
            or not login_result.get("token")
            or not login_result.get("userId")
        ):
            code = response_data.get("resultCode", "")
            desc = response_data.get("resultDesc") or response_message(res) or "无响应数据"
            self.log(f"❌ [登录失败] {masked} [{code}] {desc}")
            return None

        self.log(f"✅ [登录] {masked} 新 Token 获取成功")
        return {
            **login_result,
            "rawAndroidId": account.android_id,
            "androidId": android_shift,
        }

    def _get_ticket(self, account: Account, token: str, user_id: str) -> tuple[Optional[str], bool]:
        xml = (
            "<Request><HeaderInfos>"
            f"<Code>getSingle</Code><Timestamp>{timestamp_str()}</Timestamp>"
            "<BroadAccount></BroadAccount><BroadToken></BroadToken>"
            "<ClientType>#9.6.1#channel50#iPhone 14 Pro Max#</ClientType>"
            "<ShopId>20002</ShopId><Source>110003</Source>"
            "<SourcePassword>Sid98s</SourcePassword>"
            f"<Token>{token}</Token><UserLoginName>{account.phone}</UserLoginName>"
            "</HeaderInfos><Content><Attach>test</Attach><FieldData>"
            f"<TargetId>{encrypt_des3(user_id)}</TargetId><Url>4a6862274835b451</Url>"
            "</FieldData></Content></Request>"
        )
        res_xml = self.api(
            LOGIN_XML_URL,
            data=xml,
            headers={"Content-Type": "application/xml"},
            raw=True,
        )
        masked = mask_phone(account.phone)
        if isinstance(res_xml, str) and ("过期" in res_xml or "校验错误" in res_xml):
            self.log(f"🔁 [Token失效] {masked} 将重新登录")
            return None, True
        if not isinstance(res_xml, str) or "<Ticket>" not in res_xml:
            self.log(f"❌ [Ticket异常] {masked} 响应: {str(res_xml)[:100]}")
            return None, False
        try:
            ticket = res_xml.split("<Ticket>")[1].split("</Ticket>")[0]
            return decrypt_des3(ticket), False
        except Exception as exc:
            self.log(f"❌ [Ticket解析失败] {masked}: {exc}")
            return None, False

    def _unified_login(self, uid: str) -> str:
        body = encrypt_aes(
            {
                "ticket": uid,
                "backUrl": "https%3A%2F%2Fwapact.189.cn%3A9001",
                "platformCode": "P201010301",
                "loginType": 2,
            },
            AES_LOGIN_KEY,
            b64=True,
        )
        res = self.api(
            "https://wapact.189.cn:9001/unified/user/login",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        if isinstance(res, dict) and str(res.get("code")) == "0":
            token = str((res.get("biz") or {}).get("token") or "")
            if token:
                return f"Bearer {token}"
        self.debug(f"统一登录未获取 Bearer: {response_message(res)}")
        return ""

    def login(
        self,
        account: Account,
        state: dict[str, Any],
        retry: bool = True,
    ) -> Optional[dict[str, Any]]:
        cached = state.get(account.phone)
        if not isinstance(cached, dict):
            cached = {}

        if not (cached.get("token") and cached.get("userId")):
            fresh = self._fresh_login(account)
            if not fresh:
                return None
            state[account.phone] = fresh
            self._save_state(state)
            cached = fresh
        else:
            self.debug(f"[登录] {mask_phone(account.phone)} 使用缓存 Token")

        uid, expired = self._get_ticket(account, str(cached["token"]), str(cached["userId"]))
        if expired:
            state.pop(account.phone, None)
            self._save_state(state)
            if retry:
                return self.login(account, state, retry=False)
            return None
        if not uid:
            return None

        user = {**cached, "uid": uid, "phoneNbr": account.phone}
        if self.enable_unified_login:
            authorization = self._unified_login(uid)
            if authorization:
                user["Authorization"] = authorization
            else:
                self.log(f"⚠️ [{mask_phone(account.phone)}] 未获取转盘 Bearer，抽奖将跳过")
        return user

    def sso_sign(self, ticket: str) -> tuple[str, str]:
        res = self.api(
            SIGN_SSO_URL,
            method="GET",
            params={"ticket": ticket},
            headers={"User-Agent": self.user_agent},
        )
        if not isinstance(res, dict):
            return "", ""
        return str(res.get("sign") or ""), str(res.get("accId") or "")

    def signed(
        self,
        path: str,
        payload: dict[str, Any],
        sign_key: str,
        *,
        chunk_size: int = 32,
    ) -> Any:
        return self.api(
            f"{SIGN_BASE}/{path}",
            json={"para": encrypt_rsa(payload, chunk_size=chunk_size)},
            headers={"sign": sign_key},
        )
