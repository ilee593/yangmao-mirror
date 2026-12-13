# -*- coding: utf-8 -*-
"""福建砍价适配器：HAR 提取、状态码、imgCode 格式、自砍/互助门禁。

全部合成数据 + mock HTTP，不触网、不读真实配置、不写 HAR 内容进仓库。
"""

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_cut as C  # noqa: E402

from Crypto.Cipher import AES  # noqa: E402


def _ok(data=None):
    return {"ok": True, "code": "0000", "msg": "成功", "data": data or {}}


def _fail(code, msg=""):
    return {"ok": False, "code": code, "msg": msg, "data": None}


class ImgCodeTest(unittest.TestCase):
    def test_prefix_and_aes_roundtrip(self):
        code = C.encode_img_code("HZHF")
        self.assertEqual(len(code), C.IMG_PREFIX_LEN + 24)
        self.assertTrue(code[:C.IMG_PREFIX_LEN].isalnum())
        raw = base64.b64decode(code[C.IMG_PREFIX_LEN:])
        self.assertEqual(len(raw), 16)
        plain = AES.new(C.IMG_KEY, AES.MODE_CBC, C.IMG_IV).decrypt(raw)
        self.assertEqual(plain[:4], b"HZHF")
        self.assertEqual(plain[4:], b"\x00" * 12)

    def test_zero_padding_adds_full_block_when_aligned(self):
        code = C.encode_img_code("A" * 16)
        self.assertEqual(len(base64.b64decode(code[C.IMG_PREFIX_LEN:])), 32)

    def test_prefix_is_random(self):
        self.assertNotEqual(C.encode_img_code("HZHF")[:C.IMG_PREFIX_LEN],
                            C.encode_img_code("HZHF")[:C.IMG_PREFIX_LEN])


class HarTest(unittest.TestCase):
    def test_extract_bearer_sso_and_order_without_leaking(self):
        har = {"log": {"entries": [
            {"request": {"url": "https://wap.fj.10086.cn/bass-rechargeDrawH5/",
                         "headers": [{"name": "Authorization", "value": "Bearer abc-def-123"}]}},
            {"request": {"url": "https://wap.fj.10086.cn/bass-applet-authServer/auth/pageInit",
                         "headers": [],
                         "postData": {"text": json.dumps(
                             {"appId": 0, "sso": {"token": "sso-fake-token"}})}}},
            {"request": {"url": C.BASE + "/home?appId=0", "headers": []},
             "response": {"content": {"text": json.dumps(
                 {"code": "0000", "data": {"ownCard": {"orderId": "1234567890123456789"}}})}}},
            {"request": {"url": "https://example.com/x",
                         "headers": [{"name": "Authorization", "value": "Bearer wrong"}]}},
        ]}}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "fake.har"
            p.write_text(json.dumps(har), encoding="utf-8")
            got = C.har_credentials(p)
        self.assertEqual(got["bearer"], "abc-def-123")
        self.assertEqual(got["sso_token"], "sso-fake-token")
        self.assertEqual(got["order_id"], "1234567890123456789")

    def test_prefers_token_issued_by_auth_response(self):
        """换票响应里新签发的票优先，别取排在后面但已被替换的旧请求头。

        2026-12-03 的福建抓包就是这个形状：pageInit 换出 83e7c922，
        loginByHangYan 换出 17a9d4a1，但之后还有请求带着更早的 5420f7bc。
        """
        har = {"log": {"entries": [
            {"startedDateTime": "2026-12-03T08:01:46.000Z",
             "request": {"url": "https://wap.fj.10086.cn/bass-applet-authServer/auth/pageInit",
                         "headers": [{"name": "Authorization", "value": "Bearer old-page-000"}],
                         "postData": {"text": json.dumps(
                             {"appId": 0, "sso": {"token": "sso-page-token"}})}},
             "response": {"content": {"text": json.dumps(
                 {"code": "0000", "data": {"bind": True, "token": "issued-page-111"}})}}},
            {"startedDateTime": "2026-12-03T08:01:48.000Z",
             "request": {"url": "https://wap.fj.10086.cn/bass-applet-authServer/auth/loginByHangYan",
                         "headers": [{"name": "Authorization", "value": "Bearer old-hangyan-222"}],
                         "postData": {"text": json.dumps(
                             {"appId": 26, "openId": "1231", "token": "YZsidssolg-fake"})}},
             "response": {"content": {"text": json.dumps(
                 {"code": "0000", "data": {"bind": True, "token": "issued-hangyan-333"}})}}},
            # 旧会话的请求头排在换票之后：按「最后一个 header」取会拿到这张
            {"request": {"url": "https://wap.fj.10086.cn/bass-preferentialAreaServer/luck/index",
                         "headers": [{"name": "Authorization", "value": "Bearer stale-header-444"}]}},
            # 同一小时里活动页被重复打开：pageInit 又出现一遍（时间更早）
            {"startedDateTime": "2026-12-03T08:01:46.000Z",
             "request": {"url": "https://wap.fj.10086.cn/bass-applet-authServer/auth/pageInit",
                         "headers": [], "postData": {"text": json.dumps(
                             {"appId": 0, "sso": {"token": "sso-page-token"}})}},
             "response": {"content": {"text": json.dumps(
                 {"code": "0000", "data": {"bind": True, "token": "issued-page-111"}})}}},
        ]}}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "fake.har"
            p.write_text(json.dumps(har), encoding="utf-8")
            got = C.har_credentials(p)
        self.assertEqual(got["bearer"], "issued-hangyan-333")
        self.assertEqual(got["hangyan_token"], "YZsidssolg-fake")
        self.assertEqual(str(got["hangyan_app_id"]), "26")
        self.assertEqual(got["hangyan_open_id"], "1231")

    def test_unbound_token_is_not_taken_as_bearer(self):
        """bind=false 的票换到了也用不了，只能回落到请求头。"""
        har = {"log": {"entries": [
            {"request": {"url": "https://wap.fj.10086.cn/bass-applet-authServer/auth/pageInit",
                         "headers": [{"name": "Authorization", "value": "Bearer header-token-555"}],
                         "postData": {"text": json.dumps(
                             {"appId": 0, "sso": {"token": "sso-x"}})}},
             "response": {"content": {"text": json.dumps(
                 {"code": "0000", "data": {"bind": False, "token": "unbound-666"}})}}},
        ]}}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "fake.har"
            p.write_text(json.dumps(har), encoding="utf-8")
            self.assertEqual(C.har_credentials(p)["bearer"], "header-token-555")

    def test_broken_har(self):
        self.assertEqual(C.har_credentials("no-such-file.har"), {})
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.har"
            p.write_text("{not json", encoding="utf-8")
            self.assertEqual(C.har_credentials(p), {})

    def test_bearer_priority(self):
        cfg = {"bearer_token": "cfg-token-1234567890", "cut_bearer_token": "cut-token-1234567890"}
        self.assertEqual(C.bearer_of(cfg), "cut-token-1234567890")
        self.assertEqual(C.bearer_of({"bearer_token": "cfg-token-1234567890"}, cli_token="cli-token-123456"),
                         "cli-token-123456")
        self.assertEqual(C.bearer_of({}), "")


class _FakeSession:
    """只实现换票用到的 post；记录请求体方便断言。"""

    def __init__(self, payload):
        self._payload = payload
        self.posts = []

    def post(self, url, json=None, timeout=None, headers=None):
        self.posts.append((url, json))
        resp = mock.Mock()
        resp.json.return_value = self._payload
        return resp


class RefreshBearerTest(unittest.TestCase):
    """pageInit / loginByHangYan 两条换票链路都要能换到可用 Bearer。"""

    def test_page_init_reuses_sso(self):
        sess = _FakeSession({"code": "0000", "data": {"bind": True, "token": "new-page-token"}})
        with mock.patch.object(C, "make_session", return_value=sess), \
             mock.patch.object(C, "api_get", return_value=_ok()) as get:
            tok = C.refresh_bearer("sso-page", kind="pageInit")
        self.assertEqual(tok, "new-page-token")
        self.assertEqual(sess.posts[0][0], C.PAGE_INIT)
        self.assertEqual(sess.posts[0][1]["sso"]["token"], "sso-page")
        self.assertTrue(get.call_args.args[1].endswith("/home"))

    def test_hangyan_swaps_and_verifies_with_luck(self):
        """航眼票 → loginByHangYan → Bearer；回读走 luck/qrySubscription。"""
        sess = _FakeSession({"code": "0000", "data": {"bind": True, "token": "new-hangyan-token"}})
        with mock.patch.object(C, "make_session", return_value=sess), \
             mock.patch.object(C, "api_get", return_value=_ok()) as get:
            tok = C.refresh_bearer("YZsidssolg-x", kind="hangyan", app_id=26, open_id="1231")
        self.assertEqual(tok, "new-hangyan-token")
        url, body = sess.posts[0]
        self.assertEqual(url, C.LOGIN_HANGYAN)
        self.assertEqual(body["token"], "YZsidssolg-x")
        self.assertEqual(body["appId"], 26)
        self.assertEqual(body["openId"], "1231")
        self.assertIn("openId", body)
        self.assertEqual(get.call_args.args[1], C.LUCK_SUB)

    def test_unbound_or_expired_sso_raises(self):
        for payload in ({"code": "1001", "msg": "{}:{}"},
                        {"code": "0000", "data": {"bind": False, "token": "x"}}):
            sess = _FakeSession(payload)
            with mock.patch.object(C, "make_session", return_value=sess), \
                 mock.patch.object(C, "api_get", return_value=_ok()) as get:
                with self.assertRaises(C.CredentialExpired):
                    C.refresh_bearer("YZsidssolg-old", kind="hangyan")
            get.assert_not_called()

    def test_token_rejected_on_verify_raises(self):
        sess = _FakeSession({"code": "0000", "data": {"bind": True, "token": "t"}})
        with mock.patch.object(C, "make_session", return_value=sess), \
             mock.patch.object(C, "api_get", return_value=_fail("401", "未登陆")):
            with self.assertRaises(C.CredentialExpired):
                C.refresh_bearer("YZsidssolg-x", kind="hangyan")

    def test_any_falls_back_to_second_kind(self):
        """pageInit 票过期时自动退到航眼票，两次都失败才抛。"""
        seen = []

        def fake_refresh(sso, **kw):
            seen.append((kw.get("kind"), sso))
            if kw.get("kind") == "pageInit":
                raise C.CredentialExpired("pageInit 过期")
            return "ok-token"

        with mock.patch.object(C, "refresh_bearer", side_effect=fake_refresh):
            tok = C.refresh_bearer_any(page_sso="sso-page", hangyan_sso="sso-hangyan")
        self.assertEqual(tok, "ok-token")
        self.assertEqual([k for k, _ in seen], ["pageInit", "hangyan"])

    def test_any_without_tokens_raises(self):
        with self.assertRaises(C.CredentialExpired):
            C.refresh_bearer_any()

    def test_refresh_from_sources_prefers_config(self):
        cfg = {"cut_sso_token": "cfg-page", "cut_hangyan_token": "cfg-hangyan"}
        seen = []

        def fake_any(**kw):
            seen.append(kw)
            return "from-cfg"

        with mock.patch.object(C, "refresh_bearer_any", side_effect=fake_any):
            self.assertEqual(C.refresh_from_sources(cfg), "from-cfg")
        self.assertEqual(seen[0]["page_sso"], "cfg-page")
        self.assertEqual(seen[0]["hangyan_sso"], "cfg-hangyan")

    def test_refresh_from_sources_reads_har(self):
        har = {"sso_token": "har-page", "hangyan_token": "har-hangyan",
               "hangyan_app_id": 26, "hangyan_open_id": "1231"}
        seen = []

        def fake_any(**kw):
            seen.append(kw)
            return "from-har"

        with mock.patch.object(C, "refresh_bearer_any", side_effect=fake_any):
            self.assertEqual(C.refresh_from_sources({}, har), "from-har")
        self.assertEqual(seen[0]["page_sso"], "har-page")
        self.assertEqual(seen[0]["hangyan_sso"], "har-hangyan")


class StatusTest(unittest.TestCase):
    def test_query_status_parses_can_cut(self):
        data = {"canCut": 1, "count": 0, "ownCard": {
            "orderId": "2128390182188855298", "state": "CREATE", "bonusAmount": 0.01},
            "totalCutPrice": "0.0元", "phoneNo": "138****1234"}
        cfg = {"phone": "13800001234", "cut_bearer_token": "t" * 36}
        with mock.patch.object(C, "api_get", return_value=_ok(data)) as get:
            st = C.query_status(cfg)
        self.assertTrue(st["ok"] and st["can_cut"] and st["has_card"])
        self.assertEqual(st["order_id"], "2128390182188855298")
        self.assertEqual(st["phone_tail"], "1234")
        self.assertNotIn("13800001234", json.dumps(st))
        self.assertIn("appId", get.call_args.kwargs["params"])

    def test_query_status_401(self):
        cfg = {"cut_bearer_token": "t" * 36}
        with mock.patch.object(C, "api_get", return_value=_fail("401", "未登陆")):
            with self.assertRaises(C.CredentialExpired):
                C.query_status(cfg)

    def test_query_status_missing_token_skips(self):
        st = C.query_status({"phone": "13900005678"})
        self.assertTrue(st["skipped"])


class CutSelfTest(unittest.TestCase):
    def _cfg(self):
        return {"phone": "13800138000", "cut_bearer_token": "t" * 36}

    def test_no_card_no_post(self):
        with mock.patch.object(C, "api_get", return_value=_ok({"canCut": 1, "ownCard": None})), \
             mock.patch.object(C, "_post") as post:
            st = C.cut_self(self._cfg())
        self.assertTrue(st["skipped"])
        post.assert_not_called()

    def test_can_cut_zero_no_post(self):
        with mock.patch.object(C, "api_get", return_value=_ok(
                {"canCut": 0, "ownCard": {"orderId": "1234567890123456789"}})), \
             mock.patch.object(C, "_post") as post:
            st = C.cut_self(self._cfg())
        self.assertTrue(st["skipped"])
        post.assert_not_called()

    def test_dry_run_no_post(self):
        with mock.patch.object(C, "api_get", return_value=_ok(
                {"canCut": 1, "ownCard": {"orderId": "1234567890123456789"}})), \
             mock.patch.object(C, "_post") as post:
            st = C.cut_self(self._cfg(), dry_run=True)
        self.assertTrue(st["dry_run"])
        post.assert_not_called()

    def test_cuts_once_and_stops(self):
        data = {"canCut": 1, "ownCard": {"orderId": "1234567890123456789"}}
        with mock.patch.object(C, "api_get", return_value=_ok(data)), \
             mock.patch.object(C, "_post", return_value=_ok(
                 {"discountDesc": "0.03元", "maxCutPrice": "0.03元"})) as post:
            st = C.cut_self(self._cfg())
        self.assertTrue(st["cut_done"])
        post.assert_called_once()
        self.assertEqual(post.call_args.args[1], "/cutDiscountBySelf")
        self.assertEqual(post.call_args.args[2]["orderId"], "1234567890123456789")


class HelpCutTest(unittest.TestCase):
    def _cfg(self):
        return {"phone": "13800138000", "cut_bearer_token": "t" * 36}

    def test_missing_order_skips(self):
        with mock.patch.object(C, "_post") as post:
            st = C.help_cut(self._cfg(), "")
        self.assertFalse(st["ok"])
        post.assert_not_called()

    def test_captcha_wrong_no_retry(self):
        png = b"\x89PNG\r\n\x1a\nfake"
        with mock.patch.object(C, "_post", side_effect=[_ok(), _fail("5003", "验证码错误")]) as post, \
             mock.patch.object(C, "_captcha_png", return_value=png), \
             mock.patch.object(C, "solve_captcha", return_value="HZHF"):
            st = C.help_cut(self._cfg(), "2128390182188855298")
        self.assertFalse(st["help_done"])
        self.assertEqual(st["code"], "5003")
        self.assertEqual(post.call_count, 2)   # pageInit + cutDiscount，没有重试

    def test_help_success_once(self):
        png = b"\x89PNG\r\n\x1a\nfake"
        with mock.patch.object(C, "_post", side_effect=[
                _ok(), _ok({"discountDesc": "0.02元", "maxCutPrice": "0.2元"})]) as post, \
             mock.patch.object(C, "_captcha_png", return_value=png), \
             mock.patch.object(C, "solve_captcha", return_value="HZHF"):
            st = C.help_cut(self._cfg(), "2128390182188855298", captcha_text="HZHF")
        self.assertTrue(st["help_done"])
        body = post.call_args.args[2]
        self.assertEqual(body["orderId"], "2128390182188855298")
        self.assertEqual(len(body["imgCode"]), C.IMG_PREFIX_LEN + 24)
        self.assertEqual(post.call_count, 2)

    def test_init_failure_stops_before_captcha(self):
        with mock.patch.object(C, "_post", return_value=_fail("5004", "不可以给自己助力")), \
             mock.patch.object(C, "_captcha_png") as cap:
            st = C.help_cut(self._cfg(), "2128390182188855298")
        self.assertFalse(st["help_done"])
        cap.assert_not_called()


class CaptchaTest(unittest.TestCase):
    def test_captcha_png_plain_data_uri(self):
        png = b"\x89PNG\r\n\x1a\n" + b"1234"
        uri = "data:image/png;base64," + base64.b64encode(png).decode()
        resp = mock.Mock(text=uri)
        resp.raise_for_status = mock.Mock()
        s = mock.Mock()
        s.get.return_value = resp
        self.assertEqual(C._captcha_png(s), png)

    def test_ocr_optional(self):
        png = b"\x89PNG\r\n\x1a\n"
        self.assertEqual(C.solve_captcha(png, captcha_text=" hzhf "), "HZHF")
        with mock.patch.dict(sys.modules, {"ddddocr": None}):
            with self.assertRaises(C.CaptchaUnavailable):
                C.solve_captcha(png)


if __name__ == "__main__":
    unittest.main()
