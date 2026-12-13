# -*- coding: utf-8 -*-
"""qqt_login 一键取号登录：协议拼装与链路顺序（全 mock，不触网）。"""

import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import qqt_login as L  # noqa: E402

UA = ("Mozilla/5.0 (Linux; Android 14; V2425A) AppleWebKit/537.36 leadeon/12.5.8/CMCCIT")


class _Resp:
    def __init__(self, payload, status=200, headers=None):
        self._payload = payload
        self.status_code = status
        self.headers = headers or {}
        self.cookies = []

    def json(self):
        return self._payload


class _Cookies(dict):
    pass


class FakeSession:
    """按 URL 片段路由的假会话，记录所有请求。"""

    def __init__(self, routes):
        self.routes = routes
        self.headers = {}
        self.calls = []
        self.cookies = _Cookies()

    def get(self, url, **kw):
        self.calls.append(("GET", url, None))
        return self._hit("GET", url, None)

    def post(self, url, data=None, json=None, headers=None, timeout=None):
        self.calls.append(("POST", url, data if data is not None else json))
        return self._hit("POST", url, data if data is not None else json)

    def _hit(self, method, url, body):
        for key, fn in self.routes.items():
            if key in url:
                r = fn(body, self)
                return r if r is not None else _Resp({"status": "1"})
        if method == "GET" and "xdrNormal.html" in url:
            return _Resp({"status": "1"})   # 活动页本身不参与断言
        raise AssertionError(f"unrouted request: {method} {url}")


def _ok(payload):
    return lambda body, s: _Resp(payload)


class SignTest(unittest.TestCase):
    def test_sign_shape_is_plaintext_concat(self):
        s, tid, ts = L.ydrz_sign()
        self.assertEqual(len(tid), 32)
        self.assertEqual(len(ts), 17)
        self.assertEqual(s, f"{L.APP_ID}{tid}{ts}{tid}{L.VERSION}")
        self.assertEqual(len(s), 12 + 32 + 17 + 32 + 3)

    def test_sign_accepts_fixed_trace_and_ts(self):
        s, tid, ts = L.ydrz_sign(trace_id="a" * 32, timestamp="20260101120000123")
        self.assertEqual(tid, "a" * 32)
        self.assertEqual(ts, "20260101120000123")
        self.assertTrue(s.endswith("1.0"))


class UserInfoTest(unittest.TestCase):
    def test_base64_contains_md5_fingerprint(self):
        import base64
        v = L.user_information(UA)
        raw = base64.b64decode(v).decode("utf-8")
        platform, ua100, digest = raw.split("@@")
        self.assertEqual(platform, "Linux armv8l")
        self.assertEqual(ua100, UA[:100])
        self.assertEqual(len(digest), 32)
        # 同一输入必须稳定（服务端用于风控比对）
        self.assertEqual(v, L.user_information(UA))


class AcquireTest(unittest.TestCase):
    def test_probe_only_stops_before_get_pre_mobile(self):
        s = FakeSession({
            "tokenParam.action": _ok({"status": "1", "data": {
                "sign": "x" * 172, "appId": L.APP_ID, "version": "1.0", "reqType": "0"}}),
        })
        with mock.patch.object(L, "make_session", lambda *a, **k: s):
            res = L.acquire("12345", ua=UA, probe_only=True)
        self.assertTrue(res["probe"])
        self.assertEqual(res["sign_len"], 172)
        self.assertEqual([c[0] for c in s.calls], ["POST"])
        self.assertIn("tokenParam.action", s.calls[0][1])

    def test_token_param_rejected_raises(self):
        s = FakeSession({"tokenParam.action": _ok({"status": "0", "msg": "失败"})})
        with mock.patch.object(L, "make_session", lambda *a, **k: s):
            with self.assertRaises(L.LoginError):
                L.acquire("12345", ua=UA, probe_only=True)

    def test_wap_gateway_block_is_classified(self):
        s = FakeSession({
            "tokenParam.action": _ok({"status": "1", "data": {
                "sign": "s" * 172, "appId": L.APP_ID, "version": "1.0", "reqType": "0"}}),
            "getPreMobile": _ok({"header": {"resultCode": "0000"},
                                 "body": {"resultCode": "103111",
                                          "resultDesc": "WAP网关IP错误"}}),
        })
        with mock.patch.object(L, "make_session", lambda *a, **k: s):
            with self.assertRaises(L.LoginBlocked) as ctx:
                L.acquire("12345", ua=UA)
        self.assertEqual(ctx.exception.code, "103111")
        self.assertIn("网关", ctx.exception.desc)

    def test_full_chain_order_and_params(self):
        seen = {}

        def pre(body, s):
            seen["pre"] = body
            return _Resp({"body": {"resultCode": "103000", "token": "one-shot"}})

        def validate(body, s):
            seen["validate"] = body
            return _Resp({"status": "1", "data": {"phone": "13800001234",
                                                  "preToken": "pre-123"}})

        def do_login(body, s):
            seen["login"] = body
            s.cookies["access_token"] = "a" * 32
            return _Resp({"status": "1"})

        s = FakeSession({
            "tokenParam.action": _ok({"status": "1", "data": {
                "sign": "s" * 172, "appId": L.APP_ID, "version": "1.0",
                "reqType": "0", "expandParams": ""}}),
            "getPreMobile": pre,
            "validateTokenHttps": validate,
            "login.action": do_login,
        })
        with mock.patch.object(L, "make_session", lambda *a, **k: s):
            res = L.acquire("12345", ua=UA)

        self.assertEqual(res["phone"], "13800001234")
        self.assertEqual(res["access_token"], "a" * 32)
        # 第 3 步参数：sign/appId 来自 tokenParam，reqType 转成 int
        self.assertEqual(seen["pre"]["appId"], L.APP_ID)
        self.assertEqual(seen["pre"]["reqType"], 0)
        self.assertEqual(seen["pre"]["sign"], "s" * 172)
        self.assertEqual(len(seen["pre"]["traceId"]), 32)
        # 第 4 步：preLogin 固定 1，带 sspid
        self.assertEqual(seen["validate"]["preLogin"], 1)
        self.assertEqual(seen["validate"]["sspId"], "12345")
        self.assertEqual(seen["validate"]["token"], "one-shot")
        # 第 5 步：phone + preToken 明文
        self.assertEqual(seen["login"], {"phone": "13800001234", "preToken": "pre-123"})

    def test_login_without_cookie_is_error(self):
        s = FakeSession({
            "tokenParam.action": _ok({"status": "1", "data": {
                "sign": "s" * 172, "appId": L.APP_ID, "version": "1.0", "reqType": "0"}}),
            "getPreMobile": _ok({"body": {"resultCode": "103000", "phonescrip": "t"}}),
            "validateTokenHttps": _ok({"status": "1", "data": {
                "phone": "13800001234", "preToken": "p"}}),
            "login.action": _ok({"status": "1"}),
        })
        with mock.patch.object(L, "make_session", lambda *a, **k: s):
            with self.assertRaises(L.LoginError):
                L.acquire("12345", ua=UA)

    def test_phonescrip_is_accepted_as_token(self):
        seen = {}

        def pre(body, s):
                return _Resp({"body": {"resultCode": "103000", "phonescrip": "scrip"}})

        def validate(body, s):
            seen["validate"] = body
            return _Resp({"status": "1", "data": {"phone": "13800001234", "preToken": "p"}})

        def do_login(body, s):
            s.cookies["access_token"] = "b" * 32
            return _Resp({"status": "1"})

        s = FakeSession({
            "tokenParam.action": _ok({"status": "1", "data": {
                "sign": "s" * 172, "appId": L.APP_ID, "version": "1.0", "reqType": "0"}}),
            "getPreMobile": pre, "validateTokenHttps": validate, "login.action": do_login,
        })
        with mock.patch.object(L, "make_session", lambda *a, **k: s):
            L.acquire("12345", ua=UA)
        self.assertEqual(seen["validate"]["token"], "scrip")


class SaveTest(unittest.TestCase):
    def test_save_merges_without_touching_other_fields(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "4167.json"
            p.write_text(json.dumps({"phone": "13800138000", "bearer_token": "keep",
                                     "qqt_sspid": "11111"}), encoding="utf-8")
            L._save_config(p, access_token="c" * 32, sspid="22222",
                           referer=L.ACTIVITY + "?sspId=22222", phone="")
            cfg = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(cfg["bearer_token"], "keep")
        self.assertEqual(cfg["phone"], "13800138000")
        self.assertEqual(cfg["qqt_access_token"], "c" * 32)
        self.assertEqual(cfg["qqt_sspid"], "22222")
        self.assertIn("sspId=22222", cfg["qqt_referer"])


if __name__ == "__main__":
    unittest.main()
