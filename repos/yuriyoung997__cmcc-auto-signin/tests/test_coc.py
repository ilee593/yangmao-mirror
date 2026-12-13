# -*- coding: utf-8 -*-
"""COC 7日打卡适配器：加密、响应解析、幂等与凭证处理。

全部用合成数据 + mock，不触网、不调用真实签到接口、不读真实配置。
"""
import base64
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_coc as C  # noqa: E402


class CryptoTest(unittest.TestCase):
    def test_aurora_roundtrip(self):
        obj = {"lotteryId": "2125475757811294208", "mobile": "", "jsonExtParam": "{}"}
        body, aurora, key = C.aurora_encrypt(obj, key="0123456789abcdef")
        self.assertEqual(len(key), 16)
        self.assertEqual(C.aurora_decrypt(body, key), obj)
        # 头是 RSA-2048 密文的 base64 → 344 字符（与抓包一致）
        self.assertEqual(len(aurora), 344)
        self.assertEqual(len(base64.b64decode(aurora)), 256)

    def test_key_is_16_hex_chars(self):
        _, _, key = C.aurora_encrypt({"a": 1})
        self.assertRegex(key, r"^[0-9a-f]{16}$")

    def test_string_plaintext(self):
        body, _, key = C.aurora_encrypt("hello")
        self.assertEqual(C.aurora_decrypt(body, key), "hello")


class ResponseTest(unittest.TestCase):
    def test_ok_and_no_auth(self):
        self.assertTrue(C._is_ok({"code": "0", "success": True}))
        self.assertTrue(C._is_ok({"code": 0, "success": False}))
        self.assertFalse(C._is_ok({"code": "40", "success": False}))
        self.assertTrue(C._no_auth({"code": "40", "message": "无权限"}))
        self.assertTrue(C._no_auth({"code": "0", "message": "未登录"}))
        self.assertFalse(C._no_auth({"code": "0", "message": "成功"}))

    def test_query_status_parses_days(self):
        s = mock.Mock()
        s.post.return_value = mock.Mock(
            status_code=200,
            json=lambda: {"code": "0", "success": True,
                          "data": {"clockInDateList": ["20261202", "20261203"], "taskCompleted": "1"}},
            raise_for_status=lambda: None)
        got = C.query_status(s, "act1")
        self.assertEqual(got["days"], ["20261202", "20261203"])
        self.assertEqual(got["taskCompleted"], "1")
        body = s.post.call_args.kwargs["json"]
        self.assertEqual(body, {"activityId": "act1"})

    def test_query_status_raises_expired(self):
        s = mock.Mock()
        s.post.return_value = mock.Mock(
            json=lambda: {"code": "40", "message": "无权限", "success": False},
            raise_for_status=lambda: None)
        with self.assertRaises(C.CredentialExpired):
            C.query_status(s)


class MockSessionTest(unittest.TestCase):
    """用假 Session 走 run()，验证幂等与 header，不触网。"""

    def _session(self, before_days, after_days):
        s = mock.Mock()
        states = [before_days, after_days]
        def post(url, **kw):
            j = ({"code": "0", "success": True,
                  "data": {"clockInDateList": states.pop(0), "taskCompleted": "1"}}
                 if "consecutiveClockInQuery" in url
                 else {"code": "0", "success": True, "message": "成功"})
            return mock.Mock(status_code=200, json=lambda: j, raise_for_status=lambda: None)
        s.post.side_effect = post
        return s

    def test_already_signed_skips_clockin(self):
        today = datetime.now().strftime("%Y%m%d")
        s = self._session([today], [today])
        with mock.patch.object(C, "make_session", return_value=s), \
             mock.patch.object(C, "clock_in") as ci:
            got = C.run({}, user_token="t", phone="13800001234")
        ci.assert_not_called()
        self.assertTrue(got["today_signed"])
        self.assertFalse(got["clockin_done"])

    def test_unsigned_calls_clockin_once_then_verifies(self):
        today = datetime.now().strftime("%Y%m%d")
        s = self._session([], [today])
        with mock.patch.object(C, "make_session", return_value=s), \
             mock.patch.object(C, "clock_in") as ci, \
             mock.patch.object(C.time, "sleep"):
            got = C.run({}, user_token="t", phone="13800001234")
        ci.assert_called_once()
        self.assertTrue(got["today_signed"])
        self.assertTrue(got["clockin_done"])
        self.assertEqual(got["days_after"], [today])

    def test_dry_run_does_not_clockin(self):
        s = self._session([], [])
        with mock.patch.object(C, "make_session", return_value=s), \
             mock.patch.object(C, "clock_in") as ci:
            got = C.run({}, user_token="t", dry_run=True)
        ci.assert_not_called()
        self.assertFalse(got["clockin_done"])

    def test_clockin_headers_and_body(self):
        s = mock.Mock()
        s.post.return_value = mock.Mock(
            json=lambda: {"code": "0", "success": True, "message": "成功"},
            raise_for_status=lambda: None)
        with mock.patch.object(C, "wasm_roto", return_value=("A" * 344, "B" * 400)) as roto:
            got = C.clock_in(s, "act1")
        self.assertTrue(got["success"])
        roto.assert_called_once()
        plain = roto.call_args.args[0]
        self.assertEqual(plain["lotteryId"], "act1")
        self.assertEqual(json.loads(plain["jsonExtParam"]), {"touchCode": C.DEFAULT_TOUCH_CODE})
        headers = s.post.call_args.kwargs["headers"]
        self.assertEqual(headers["coc-en-version"], C.EN_VERSION)
        self.assertEqual(headers["coc-aurora"], "A" * 344)
        self.assertEqual(s.post.call_args.kwargs["json"], {"cocEnContent": "B" * 400})


class HarTest(unittest.TestCase):
    def test_extracts_user_token_only(self):
        har = {"log": {"entries": [
            {"request": {"url": "https://dev.coc.10086.cn/coc/activities/prize/clockIn",
                         "headers": [{"name": "Cookie",
                                      "value": "gdp=1; User-Token=abc123; other=2"}]}},
            {"request": {"url": "https://other.example/x",
                         "headers": [{"name": "Cookie", "value": "User-Token=WRONG"}]}},
            {"request": {"url": "https://dev.coc.10086.cn/coc/user/loginCheck"},
             "response": {"content": {"text": json.dumps(
                 {"data": {"maskedMobile": "138****3239"}})}}},
        ]}}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.har"
            p.write_text(json.dumps(har), encoding="utf-8")
            got = C.har_credentials(p)
        self.assertEqual(got["user_token"], "abc123")
        self.assertEqual(got["masked_mobile"], "138****3239")

    def test_broken_har(self):
        self.assertEqual(C.har_credentials("no-such.har"), {})


class Lucky3Test(unittest.TestCase):
    """幸运三日签：先查 signToday → 只签一次 → 回读确认，全程 mock。"""

    def _session(self, states):
        s = mock.Mock()
        it = iter(states)

        def post(url, **kw):
            if C.P3_SIGN_INFO in url:
                signed, count = next(it)
                j = {"resultCode": 0, "msg": "success",
                     "data": {"taskId": C.LUCKY_TASK_ID, "signToday": signed,
                              "accumulateCount": count, "limitCount": False,
                              "skuList": []}}
            elif C.P3_SIGN in url:
                j = {"resultCode": 0, "msg": "success",
                     "data": [{"awardName": "签到即得2GB"}]}
            elif C.P3_LOTTERY in url:
                j = {"resultCode": 0,
                     "data": {"activity": {"name": "新版幸运三日签"},
                              "resultCode": -61004, "resultMsg": "没有抽奖次数"}}
            elif C.P3_GROWTH in url:
                j = {"resultCode": 0, "data": []}
            else:
                j = {"resultCode": 0, "data": {}}
            return mock.Mock(status_code=200, json=lambda j=j: j,
                             raise_for_status=lambda: None)
        s.post.side_effect = post
        return s

    def test_status_reads_sign_today_and_lotteries(self):
        s = self._session([(True, 1)])
        got = C.lucky_status(s)
        self.assertTrue(got["sign_today"])
        self.assertEqual(got["accumulate_count"], 1)
        self.assertEqual(len(got["lotteries"]), 3)
        self.assertEqual(got["lotteries"][0]["result_code"], -61004)
        self.assertEqual(got["lotteries"][0]["name"], "新版幸运三日签")

    def test_status_no_auth_raises_expired(self):
        s = mock.Mock()
        s.post.return_value = mock.Mock(
            status_code=200, json=lambda: {"resultCode": 40, "msg": "未登录"},
            raise_for_status=lambda: None)
        with self.assertRaises(C.CredentialExpired):
            C.lucky_status(s)

    def test_already_signed_skips(self):
        s = self._session([(True, 1)])
        with mock.patch.object(C, "make_session", return_value=s), \
             mock.patch.object(C, "lucky_sign") as sg:
            got = C.run_lucky({}, user_token="t", phone="13800001234")
        sg.assert_not_called()
        self.assertTrue(got["today_signed"])
        self.assertFalse(got["signed_now"])

    def test_unsigned_signs_once_then_verifies(self):
        s = self._session([(False, 0), (True, 1)])
        with mock.patch.object(C, "make_session", return_value=s), \
             mock.patch.object(C, "lucky_sign") as sg, \
             mock.patch.object(C.time, "sleep"):
            got = C.run_lucky({}, user_token="t", phone="13800001234")
        sg.assert_called_once()
        self.assertTrue(got["signed_now"])
        self.assertTrue(got["today_signed"])
        self.assertEqual(got["accumulate_before"], 0)
        self.assertEqual(got["accumulate_after"], 1)

    def test_dry_run_does_not_sign(self):
        s = self._session([(False, 0)])
        with mock.patch.object(C, "make_session", return_value=s), \
             mock.patch.object(C, "lucky_sign") as sg:
            got = C.run_lucky({}, user_token="t", dry_run=True)
        sg.assert_not_called()
        self.assertFalse(got["signed_now"])

    def test_sign_body_fields(self):
        s = self._session([(False, 0)])
        got = C.lucky_sign(s, "wt-ac-1")
        self.assertTrue(got["success"])
        self.assertEqual(got["awards"], ["签到即得2GB"])
        call = next(c for c in s.post.call_args_list if C.P3_SIGN in c.args[0])
        body = call.kwargs["json"]
        self.assertEqual(body, {"taskId": 3157, "channelCode": "P00000050508",
                                "needLimit": 0, "wtAc": "P00000050508_",
                                "wtAcId": "wt-ac-1"})

    def test_limit_count_skips(self):
        s = mock.Mock()
        s.post.return_value = mock.Mock(
            status_code=200,
            json=lambda: {"resultCode": 0, "data": {"signToday": False,
                          "accumulateCount": 0, "limitCount": True}},
            raise_for_status=lambda: None)
        with mock.patch.object(C, "make_session", return_value=s), \
             mock.patch.object(C, "lucky_sign") as sg:
            got = C.run_lucky({}, user_token="t")
        sg.assert_not_called()
        self.assertFalse(got["signed_now"])

    def test_har_phone_header_fallback(self):
        har = {"log": {"entries": [
            {"request": {"url": "https://dev.coc.10086.cn/coc3/cmpp-manage/task/getTaskSignInfo",
                         "headers": [{"name": "phone", "value": "ABCDEFGHIJ"}]}},
        ]}}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "y.har"
            p.write_text(json.dumps(har), encoding="utf-8")
            got = C.har_credentials(p)
        self.assertEqual(got["user_token"], "ABCDEFGHIJ")


class DateTest(unittest.TestCase):
    def test_today_format(self):
        self.assertRegex(C.today_str(), r"^\d{8}$")


if __name__ == "__main__":
    unittest.main()


class LoginFromAppTokenTest(unittest.TestCase):
    """app_token（JSESSIONID=…）换 coc3 token：只 mock requests.post。"""

    TICKET = ("JSESSIONID=aaaa-bbbb; UID=u1; Comment=SessionServer-unity; "
              "Path=/;HTTPOnly; ticketID=SuZhou; Secure")

    def _resp(self, payload):
        r = mock.Mock()
        r.json.return_value = payload
        return r

    def test_success_strips_secure_and_returns_token(self):
        with mock.patch.object(C.requests, "post",
                               return_value=self._resp({"code": "0", "data": {"token": "TKN"}})) as p:
            self.assertEqual(C.login_from_app_token(self.TICKET), "TKN")
        body = p.call_args.kwargs["json"]
        self.assertFalse(body["ticket"].endswith("Secure"))
        self.assertEqual(body["ticket"], body["jsid"])
        self.assertEqual(body["ticketType"], 11)

    def test_expired_returns_empty(self):
        with mock.patch.object(C.requests, "post",
                               return_value=self._resp({"code": "40006", "data": None})):
            self.assertEqual(C.login_from_app_token(self.TICKET), "")

    def test_bad_input_makes_no_request(self):
        with mock.patch.object(C.requests, "post") as p:
            self.assertEqual(C.login_from_app_token(""), "")
            self.assertEqual(C.login_from_app_token("abc"), "")
        p.assert_not_called()

    def test_network_error_returns_empty(self):
        with mock.patch.object(C.requests, "post", side_effect=OSError("boom")):
            self.assertEqual(C.login_from_app_token(self.TICKET), "")
