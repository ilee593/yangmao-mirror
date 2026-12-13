# -*- coding: utf-8 -*-
"""全球通适配器：HAR 提取、签到、保守补签、凭证失效识别。

全部用合成数据 + mock HTTP，不触网、不读写真实配置。
"""

import io
import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_qqt as Q  # noqa: E402
import har_import as HI  # noqa: E402
import run_all  # noqa: E402


def _info(*days, resign_num=0):
    return {"signDates": list(days), "reSignNum": resign_num}


def _day(n, signed=False, resign=None, task=None):
    d = {"dayNum": n, "signStatus": 1 if signed else 0, "newPrize": None,
         "task": task, "reSign": resign}
    return d


class HarCredentialTest(unittest.TestCase):
    def _har(self, entries):
        return {"log": {"entries": entries}}

    def test_extracts_token_jsessionid_sspid(self):
        har = self._har([
            {"request": {"url": "https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/sign/info",
                         "headers": [{"name": "Cookie",
                                      "value": "a=1; access_token=tok123; JSESSIONID=js456"},
                                     {"name": "Referer",
                                      "value": "https://qqt-res.cmicrwx.cn/x/xdrNormal.html"}]}},
            {"request": {"url": "https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/leadeonLogin.action",
                         "headers": [],
                         "postData": {"text": json.dumps({"token": "secret", "sspId": "12345"})}}},
            {"request": {"url": "https://example.com/other",
                         "headers": [{"name": "Cookie", "value": "access_token=wrong"}]}},
        ])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "fake.har"
            p.write_text(json.dumps(har), encoding="utf-8")
            got = Q.har_credentials(p)
        self.assertEqual(got["access_token"], "tok123")
        self.assertEqual(got["jsessionid"], "js456")
        self.assertEqual(got["sspid"], "12345")
        self.assertIn("qqt-res.cmicrwx.cn", got["referer"])

    def test_missing_or_broken_har_returns_empty(self):
        self.assertEqual(Q.har_credentials("no-such-file.har"), {})
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "broken.har"
            p.write_text("{not json", encoding="utf-8")
            self.assertEqual(Q.har_credentials(p), {})

    def test_sspid_from_activity_url(self):
        har = self._har([{"request": {
            "url": "https://qqt-res.cmicrwx.cn/res/wap/xdrNormal.html?sspId=67890&yx=1",
            "headers": []}}])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "h.har"
            p.write_text(json.dumps(har), encoding="utf-8")
            self.assertEqual(Q.har_credentials(p)["sspid"], "67890")

    def test_set_cookie_fallback(self):
        har = self._har([{"request": {"url": "https://qqt.cmicrwx.cn/x", "headers": []},
                          "response": {"headers": [
                              {"name": "Set-Cookie", "value": "access_token=fromresp; Path=/"}]}}])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "h.har"
            p.write_text(json.dumps(har), encoding="utf-8")
            self.assertEqual(Q.har_credentials(p)["access_token"], "fromresp")


class QqtHarImportTest(unittest.TestCase):
    """真实 HAR 的全球通导入：只按完整手机号匹配，不输出凭据。"""

    @staticmethod
    def _token(i):
        return f"{i:02d}" + "a" * 30

    def _har(self, *accounts):
        entries = []
        for i, (phone, token, sspid) in enumerate(accounts):
            entries.append({
                "startedDateTime": f"2026-12-03T03:18:4{i}Z",
                "request": {
                    "url": "https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/leadeonLogin.action?0.1=2",
                    "headers": [],
                    "postData": {"text": json.dumps(
                        {"token": "jwt-secret", "sspId": sspid})},
                },
                "response": {
                    "headers": [{"name": "Set-Cookie",
                                 "value": f"access_token={token}; Path=/; Domain=qqt.cmicrwx.cn"}],
                    "content": {"text": json.dumps({
                        "status": "1", "msg": "ok",
                        "data": {"phone": phone, "huoshanCode": "x" * 16}})},
                },
            })
            entries.append({
                "startedDateTime": f"2026-12-03T03:18:5{i}Z",
                "request": {
                    "url": "https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/sign/info",
                    "headers": [
                        {"name": "Cookie",
                         "value": f"access_token={token}; JSESSIONID=js{i}"},
                        {"name": "Referer",
                         "value": f"https://qqt-res.cmicrwx.cn/res/wap/xdrNormal.html?sspId={sspid}"},
                    ],
                },
            })
        return json.dumps({"log": {"entries": entries}})

    def test_parse_token_phone_sspid_jsessionid(self):
        tok = self._token(1)
        p = HI.parse_har_text(self._har(("13800138000", tok, "12345")))
        entry = p["qqt"]["13800138000"]
        self.assertEqual(entry["token"], tok)
        self.assertEqual(entry["sspid"], "12345")
        self.assertEqual(entry["jsessionid"], "js0")
        self.assertIn("qqt-res.cmicrwx.cn", entry["referer"])
        self.assertTrue(p["qqt_seen"])
        self.assertEqual(p["qqt_phones"], ["13800138000"])

    def test_token_without_phone_is_not_importable(self):
        har = {"log": {"entries": [{
            "startedDateTime": "2026-12-03T03:18:47Z",
            "request": {"url": "https://qqt.cmicrwx.cn/x/sign/info",
                        "headers": [{"name": "Cookie",
                                     "value": f"access_token={self._token(2)}"}]},
        }]}}
        p = HI.parse_har_text(json.dumps(har))
        self.assertEqual(p["qqt"], {})
        self.assertTrue(p["qqt_seen"])

    def test_single_phone_with_multiple_tokens_is_skipped(self):
        phone = "13800138000"
        har = {"log": {"entries": [
            {"startedDateTime": "2026-12-03T03:18:47Z",
             "request": {"url": "https://qqt.cmicrwx.cn/x/leadeonLogin.action",
                         "headers": [],
                         "postData": {"text": json.dumps({"sspId": "12345"})}},
             "response": {"headers": [],
                          "content": {"text": json.dumps(
                              {"status": "1", "data": {"phone": phone}})}}},
            {"startedDateTime": "2026-12-03T03:18:51Z",
             "request": {"url": "https://qqt.cmicrwx.cn/x/sign/info",
                         "headers": [{"name": "Cookie",
                                      "value": f"access_token={self._token(4)}"}]}},
            {"startedDateTime": "2026-12-03T03:18:52Z",
             "request": {"url": "https://qqt.cmicrwx.cn/x/sign/info",
                         "headers": [{"name": "Cookie",
                                      "value": f"access_token={self._token(5)}"}]}},
        ]}}
        p = HI.parse_har_text(json.dumps(har))
        self.assertEqual(p["qqt"], {}, "多个 token 无法归属同一手机号时必须跳过")

    def test_two_accounts_keep_separate_tokens(self):
        t1, t2 = self._token(1), self._token(2)
        p = HI.parse_har_text(self._har(("13800138000", t1, "12345"),
                                        ("13900005678", t2, "67890")))
        self.assertEqual(p["qqt"]["13800138000"]["token"], t1)
        self.assertEqual(p["qqt"]["13900005678"]["token"], t2)

    def test_imports_only_existing_global_account(self):
        t1, t2 = self._token(1), self._token(2)
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs").mkdir()
            good = base / "configs" / "8000.json"
            normal = base / "configs" / "5678.json"
            good.write_text(json.dumps(
                {"phone": "13800138000", "account_type": "global",
                 "app_token": "keep-me"}), encoding="utf-8")
            normal.write_text(json.dumps(
                {"phone": "13900005678", "account_type": "normal"}), encoding="utf-8")
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(self._har(("13800138000", t1, "12345"),
                                           ("13900005678", t2, "67890")))
            cfg = json.loads(good.read_text(encoding="utf-8"))
            self.assertEqual(cfg["qqt_access_token"], t1)
            self.assertEqual(cfg["qqt_sspid"], "12345")
            self.assertEqual(cfg["app_token"], "keep-me")
            self.assertNotIn("qqt_access_token",
                             json.loads(normal.read_text(encoding="utf-8")))
            report = "\n".join(lines)
            self.assertIn("✓ 全球通 8000", report)
            self.assertIn("✗ 全球通 5678", report)
            self.assertNotIn(t1, report)
            self.assertNotIn(t2, report)

    def test_matches_custom_filename_by_exact_phone(self):
        tok = self._token(6)
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs").mkdir()
            custom = base / "configs" / "my-qqt-account.json"
            custom.write_text(json.dumps(
                {"phone": "13800138000", "account_type": "global"}), encoding="utf-8")
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(self._har(("13800138000", tok, "12345")))
            cfg = json.loads(custom.read_text(encoding="utf-8"))
            self.assertEqual(cfg["qqt_access_token"], tok)
            self.assertIn("✓ 全球通 my-qqt-account", "\n".join(lines))

    def test_does_not_create_config_for_unknown_phone(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs").mkdir()
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(self._har(("13800138000", self._token(1), "12345")))
            self.assertFalse((base / "configs" / "8000.json").exists())
            self.assertIn("没有对应账号", "\n".join(lines))

    def test_token_without_phone_keeps_source_har(self):
        tok = self._token(3)
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs").mkdir()
            src = base / "nophone.har"
            text = json.dumps({"log": {"entries": [{
                "startedDateTime": "2026-12-03T03:18:47Z",
                "request": {"url": "https://qqt.cmicrwx.cn/x/sign/info",
                            "headers": [{"name": "Cookie",
                                         "value": f"access_token={tok}"}]},
            }]}})
            src.write_text(text, encoding="utf-8")
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(text, source_path=src)
            self.assertTrue(src.exists(), "抓到 token 但没写入时必须保留以便重试")
            self.assertIn(HI.KEPT_HINT, lines)
            self.assertFalse(any(line.startswith("✓") for line in lines))
            self.assertNotIn(tok, "\n".join(lines))


class QqtMaskedHarImportTest(unittest.TestCase):
    """真实 HAR 的全球通号码是脱敏格式：只按 global 标签 + 可见前后缀唯一匹配。"""

    @staticmethod
    def _token(i):
        return f"{i:02d}" + "b" * 30

    def _har(self, *accounts, bind_token=True, tokens_after=None):
        """(masked_phone, token, sspid)；bind_token=False 时 token 只出现在后续请求。"""
        entries = []
        for i, (masked, token, sspid) in enumerate(accounts):
            resp_headers = []
            if bind_token:
                resp_headers.append({"name": "Set-Cookie",
                                     "value": f"access_token={token}; Path=/; Domain=qqt.cmicrwx.cn"})
            entries.append({
                "startedDateTime": f"2026-12-03T03:18:4{i}Z",
                "request": {
                    "url": "https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/leadeonLogin.action",
                    "headers": [],
                    "postData": {"text": json.dumps({"sspId": sspid})},
                },
                "response": {
                    "headers": resp_headers,
                    "content": {"text": json.dumps({
                        "status": "1", "msg": "ok",
                        "data": {"phone": masked, "huoshanCode": "x" * 16}})},
                },
            })
            entries.append({
                "startedDateTime": f"2026-12-03T03:18:5{i}Z",
                "request": {
                    "url": "https://qqt.cmicrwx.cn/2016tyjf/xhmqqthy/sign/info",
                    "headers": [
                        {"name": "Cookie",
                         "value": f"access_token={token}; JSESSIONID=js{i}"},
                        {"name": "Referer",
                         "value": f"https://qqt-res.cmicrwx.cn/res/wap/xdrNormal.html?sspId={sspid}"},
                    ],
                },
            })
        for j, tok in enumerate(tokens_after or []):
            entries.append({
                "startedDateTime": f"2026-12-03T03:19:5{j}Z",
                "request": {"url": "https://qqt.cmicrwx.cn/x/sign/info",
                            "headers": [{"name": "Cookie", "value": f"access_token={tok}"}]},
            })
        return json.dumps({"log": {"entries": entries}})

    def _base(self, td):
        base = Path(td)
        (base / "configs").mkdir()
        return base

    def _with_national(self, har, *phones):
        """在 HAR 头部补上全国登录（appTokenLogin）确认的完整号码。"""
        data = json.loads(har)
        for i, phone in enumerate(phones):
            data["log"]["entries"].insert(0, {
                "startedDateTime": f"2026-12-03T03:17:0{i}Z",
                "request": {
                    "url": "https://wx.10086.cn/qwhdhub/api/appTokenLogin",
                    "headers": [],
                    "postData": {"text": json.dumps({
                        "token": "JSESSIONID=abc; UID=1; ticketID=t",
                        "userCheckId": format(int(phone), "x"),
                    })},
                },
            })
        return json.dumps(data)

    def _apply_quiet(self, base, har):
        # 只测全球通归属：全国票据验证需要联网，这里不跑。
        with mock.patch.object(HI, "BASE", base), \
                mock.patch.object(HI, "_import_national", lambda *a: None):
            return HI.apply(har)

    def test_national_full_phone_narrows_masked_candidates(self):
        tok = self._token(11)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            a = base / "configs" / "8000.json"
            b = base / "configs" / "8000b.json"
            a.write_text(json.dumps({"phone": "13800138000", "account_type": "global"}),
                         encoding="utf-8")
            b.write_text(json.dumps({"phone": "13800008000", "account_type": "global"}),
                         encoding="utf-8")
            har = self._with_national(
                self._har(("138****8000", tok, "12345")), "13800138000")
            lines = self._apply_quiet(base, har)
            self.assertEqual(json.loads(a.read_text(encoding="utf-8"))["qqt_access_token"], tok)
            self.assertNotIn("qqt_access_token", json.loads(b.read_text(encoding="utf-8")))
            self.assertIn("✓ 全球通 8000", "\n".join(lines))

    def test_national_confirmed_normal_account_is_not_written(self):
        tok = self._token(12)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            f = base / "configs" / "8000.json"
            f.write_text(json.dumps({"phone": "13800138000"}), encoding="utf-8")
            har = self._with_national(
                self._har(("138****8000", tok, "12345")), "13800138000")
            lines = self._apply_quiet(base, har)
            self.assertNotIn("qqt_access_token", json.loads(f.read_text(encoding="utf-8")))
            self.assertIn("全国登录确认的账号不是全球通", "\n".join(lines))

    def test_multi_account_har_attributes_only_matching_national_phone(self):
        t2 = self._token(14)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            a = base / "configs" / "8000.json"
            b = base / "configs" / "5678.json"
            a.write_text(json.dumps({"phone": "13800138000", "account_type": "global"}),
                         encoding="utf-8")
            b.write_text(json.dumps({"phone": "13900005678", "account_type": "global"}),
                         encoding="utf-8")
            har = self._with_national(
                self._har(("139****5678", t2, "67890")),
                "13800138000", "13900005678")
            lines = self._apply_quiet(base, har)
            self.assertNotIn("qqt_access_token", json.loads(a.read_text(encoding="utf-8")))
            self.assertEqual(json.loads(b.read_text(encoding="utf-8"))["qqt_access_token"], t2)
            self.assertNotIn(t2, "\n".join(lines))

    def test_national_phone_mismatch_does_not_force_attribution(self):
        tok = self._token(15)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            f = base / "configs" / "8000.json"
            f.write_text(json.dumps({"phone": "13800138000", "account_type": "global"}),
                         encoding="utf-8")
            har = self._with_national(
                self._har(("139****5678", tok, "67890")), "13800138000")
            lines = self._apply_quiet(base, har)
            self.assertNotIn("qqt_access_token", json.loads(f.read_text(encoding="utf-8")))
            self.assertIn("没有可见位匹配", "\n".join(lines))

    def test_two_national_phones_with_same_visible_digits_is_ambiguous(self):
        tok = self._token(16)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            a = base / "configs" / "8000.json"
            b = base / "configs" / "8000b.json"
            a.write_text(json.dumps({"phone": "13800138000", "account_type": "global"}),
                         encoding="utf-8")
            b.write_text(json.dumps({"phone": "13800008000", "account_type": "global"}),
                         encoding="utf-8")
            har = self._with_national(
                self._har(("138****8000", tok, "12345")),
                "13800138000", "13800008000")
            lines = self._apply_quiet(base, har)
            self.assertNotIn("qqt_access_token", json.loads(a.read_text(encoding="utf-8")))
            self.assertNotIn("qqt_access_token", json.loads(b.read_text(encoding="utf-8")))
            self.assertIn("都符合可见位", "\n".join(lines))

    def test_masked_unique_global_is_imported(self):
        tok = self._token(1)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            cfg_path = base / "configs" / "8000.json"
            cfg_path.write_text(json.dumps(
                {"phone": "13800138000", "account_type": "global",
                 "app_token": "keep-me"}), encoding="utf-8")
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(self._har(("138****8000", tok, "12345")))
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(cfg["qqt_access_token"], tok)
            self.assertEqual(cfg["qqt_sspid"], "12345")
            self.assertEqual(cfg["app_token"], "keep-me")
            report = "\n".join(lines)
            self.assertIn("✓ 全球通 8000", report)
            self.assertNotIn(tok, report)

    def test_masked_ambiguous_global_is_not_written(self):
        tok = self._token(2)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            a = base / "configs" / "8000.json"
            b = base / "configs" / "8000-copy.json"
            a.write_text(json.dumps({"phone": "13800138000", "account_type": "global"}),
                         encoding="utf-8")
            b.write_text(json.dumps({"phone": "13800138000", "account_type": "global"}),
                         encoding="utf-8")
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(self._har(("138****8000", tok, "12345")))
            self.assertNotIn("qqt_access_token", json.loads(a.read_text(encoding="utf-8")))
            self.assertNotIn("qqt_access_token", json.loads(b.read_text(encoding="utf-8")))
            report = "\n".join(lines)
            self.assertIn("138****8000", report)
            self.assertIn("多个全球通账号", report)

    def test_masked_matching_normal_account_is_not_written(self):
        tok = self._token(3)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            f = base / "configs" / "8000.json"
            f.write_text(json.dumps({"phone": "13800138000"}), encoding="utf-8")
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(self._har(("138****8000", tok, "12345")))
            cfg = json.loads(f.read_text(encoding="utf-8"))
            self.assertNotIn("qqt_access_token", cfg)
            self.assertIn("都不是全球通", "\n".join(lines))

    def test_masked_without_matching_account_is_not_written(self):
        tok = self._token(4)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            f = base / "configs" / "9000.json"
            f.write_text(json.dumps({"phone": "13900005678", "account_type": "global"}),
                         encoding="utf-8")
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(self._har(("138****8000", tok, "12345")))
            self.assertNotIn("qqt_access_token", json.loads(f.read_text(encoding="utf-8")))
            self.assertIn("没有可见位匹配", "\n".join(lines))

    def test_two_masked_accounts_map_to_their_own_configs(self):
        t1, t2 = self._token(5), self._token(6)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            a = base / "configs" / "8000.json"
            b = base / "configs" / "5678.json"
            a.write_text(json.dumps({"phone": "13800138000", "account_type": "global"}),
                         encoding="utf-8")
            b.write_text(json.dumps({"phone": "13900005678", "account_type": "global"}),
                         encoding="utf-8")
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(self._har(("138****8000", t1, "12345"),
                                           ("139****5678", t2, "67890")))
            self.assertEqual(json.loads(a.read_text(encoding="utf-8"))["qqt_access_token"], t1)
            self.assertEqual(json.loads(b.read_text(encoding="utf-8"))["qqt_access_token"], t2)
            self.assertNotIn(t1, "\n".join(lines))
            self.assertNotIn(t2, "\n".join(lines))

    def test_masked_with_multiple_unbound_tokens_is_not_written(self):
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            f = base / "configs" / "8000.json"
            f.write_text(json.dumps({"phone": "13800138000", "account_type": "global"}),
                         encoding="utf-8")
            har = self._har(("138****8000", self._token(7), "12345"),
                            bind_token=False,
                            tokens_after=[self._token(8), self._token(9)])
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(har)
            self.assertNotIn("qqt_access_token", json.loads(f.read_text(encoding="utf-8")))
            self.assertIn("无法安全确认归属", "\n".join(lines))

    def test_no_phone_evidence_with_single_global_label_is_not_written(self):
        tok = self._token(10)
        with tempfile.TemporaryDirectory() as td:
            base = self._base(td)
            f = base / "configs" / "8000.json"
            f.write_text(json.dumps({"phone": "13800138000", "account_type": "global"}),
                         encoding="utf-8")
            har = json.dumps({"log": {"entries": [{
                "startedDateTime": "2026-12-03T03:18:47Z",
                "request": {"url": "https://qqt.cmicrwx.cn/x/sign/info",
                            "headers": [{"name": "Cookie",
                                         "value": f"access_token={tok}"}]},
            }]}})
            with mock.patch.object(HI, "BASE", base):
                lines = HI.apply(har)
            self.assertNotIn("qqt_access_token", json.loads(f.read_text(encoding="utf-8")))
            report = "\n".join(lines)
            self.assertIn("没有手机号证据", report)
            self.assertIn("1 个全球通账号", report)
            self.assertNotIn(tok, report)


class QqtSelectionTest(unittest.TestCase):
    def test_only_global_with_token_is_selected(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            a = d / "a.json"
            b = d / "b.json"
            c = d / "c.json"
            a.write_text(json.dumps({"account_type": "global",
                                     "qqt_access_token": "tok"}), encoding="utf-8")
            b.write_text(json.dumps({"account_type": "global"}), encoding="utf-8")
            c.write_text(json.dumps({"account_type": "normal",
                                     "qqt_access_token": "tok"}), encoding="utf-8")
            self.assertEqual(run_all.select_qqt_confs([a, b, c]), [a])
            # 旧账号没有 account_type 字段 → 普通，不得入选
            old = d / "old.json"
            old.write_text(json.dumps({"qqt_access_token": "tok"}), encoding="utf-8")
            self.assertEqual(run_all.select_qqt_confs([old]), [])


class ResignPlanTest(unittest.TestCase):
    def test_no_quota_means_no_plan(self):
        plan, _ = Q.resign_plan(_info(_day(2, resign=True, task={"taskId": 9}), resign_num=0))
        self.assertEqual(plan, [])

    def test_requires_task_id(self):
        info = _info(_day(2, resign=True, task=None), resign_num=3)
        plan, skipped = Q.resign_plan(info)
        self.assertEqual(plan, [])
        self.assertTrue(any("taskId" in why for _d, why in skipped))

    def test_skips_today_and_signed(self):
        info = _info(_day(2, signed=True, resign=True, task={"taskId": 7}),
                     _day(3, resign=True, task={"taskId": 8}),
                     resign_num=3)
        plan, _ = Q.resign_plan(info, today_day=3)
        self.assertEqual(plan, [])

    def test_only_explicit_flags_are_planned(self):
        info = _info(_day(1, resign=False, task={"taskId": 1}),
                     _day(2, resign=True, task={"taskId": 2}),
                     _day(3, resign=True, task={"taskId": 3}),
                     resign_num=1)
        plan, _ = Q.resign_plan(info, today_day=None, max_n=3)
        self.assertEqual(plan, [{"dayNum": 2, "taskId": 2}])  # 受 reSignNum=1 限制


class RunSignTest(unittest.TestCase):
    def test_normal_account_is_refused_before_any_request(self):
        with self.assertRaises(RuntimeError):
            Q.run({"account_type": "normal"}, access_token="tok", sspid="1")

    def _run(self, responses, **kw):
        calls = []
        it = iter(responses)

        def fake_call(s, method, path, body=None):
            calls.append((method, path, body))
            return next(it)

        args = dict(access_token="tok", sspid="12345", phone="13800138000")
        args.update(kw)
        with mock.patch.object(Q, "call", fake_call), \
                mock.patch.object(Q.time, "sleep", lambda *_: None), \
                mock.patch.object(Q.random, "uniform", lambda a, b: 0):
            res = Q.run({}, **args)
        return res, calls

    def test_signs_once_and_never_resigns_today(self):
        before = _info(_day(1, signed=True), _day(2), resign_num=1)
        after = _info(_day(1, signed=True), _day(2, signed=True), resign_num=1)
        res, calls = self._run([
            {"status": "1", "msg": "ok", "data": before},
            {"status": "1", "msg": "ok", "data": None},
            {"status": "1", "msg": "ok", "data": after},
        ])
        self.assertTrue(res["today_signed"])
        self.assertEqual(res["resign_done"], 0)
        posts = [c for c in calls if c[0] == "POST"]
        self.assertEqual(posts, [("POST", Q.P_SIGN, {"sspid": "12345"})])

    def test_resigns_only_explicit_past_day(self):
        before = _info(_day(2, signed=True), _day(3, resign=True, task={"taskId": 55}),
                       resign_num=1)
        after = _info(_day(2, signed=True), _day(3, resign=True, task={"taskId": 55}),
                      _day(4, signed=True), resign_num=1)
        final = _info(_day(2, signed=True), _day(3, signed=True),
                      _day(4, signed=True), resign_num=0)
        res, calls = self._run([
            {"status": "1", "msg": "ok", "data": before},
            {"status": "1", "msg": "ok", "data": None},
            {"status": "1", "msg": "ok", "data": after},
            {"status": "1", "msg": "ok", "data": None},
            {"status": "1", "msg": "ok", "data": final},
        ])
        self.assertEqual(res["resign_done"], 1)
        resign_calls = [c for c in calls if c[1] == Q.P_RESIGN]
        self.assertEqual(resign_calls,
                         [("POST", Q.P_RESIGN,
                           {"dayNum": 3, "taskId": 55, "sspid": "12345"})])
        self.assertEqual(res["reSignNum"], 0)

    def test_no_resign_flag_skips_write(self):
        info = _info(_day(3, resign=True, task={"taskId": 55}), resign_num=2)
        res, calls = self._run([
            {"status": "1", "msg": "ok", "data": info},
            {"status": "1", "msg": "ok", "data": None},
            {"status": "1", "msg": "ok", "data": info},
        ], resign=False)
        self.assertEqual(res["resign_done"], 0)
        self.assertFalse(any(c[1] == Q.P_RESIGN for c in calls))

    def test_already_signed_message_is_not_failure(self):
        info = _info(_day(1, signed=True), resign_num=0)
        res, _ = self._run([
            {"status": "1", "msg": "ok", "data": info},
            {"status": "0", "msg": "今天已签到", "data": None},
            {"status": "1", "msg": "ok", "data": info},
        ])
        self.assertTrue(res["today_signed"])

    def test_post_sign_read_failure_does_not_fail_or_resign(self):
        before = _info(_day(3, resign=True, task={"taskId": 9}), resign_num=2)
        calls = []

        def fake_call(s, method, path, body=None):
            calls.append((method, path, body))
            if len(calls) == 1:
                return {"status": "1", "data": before}
            if len(calls) == 2:
                return {"status": "1", "msg": "ok", "data": None}
            raise RuntimeError("网络抖了一下")

        with mock.patch.object(Q, "call", fake_call), \
                mock.patch.object(Q.time, "sleep", lambda *_: None), \
                mock.patch.object(Q.random, "uniform", lambda a, b: 0):
            res = Q.run({}, access_token="tok", sspid="12345")
        self.assertTrue(res["today_signed"])
        self.assertEqual(res["resign_done"], 0)
        self.assertFalse(any(c[1] == Q.P_RESIGN for c in calls))

    def test_missing_sspid_blocks_write_before_any_request(self):
        calls = []
        with mock.patch.object(Q, "call", lambda *a, **k: calls.append(a)), \
                self.assertRaises(RuntimeError):
            Q.run({}, access_token="tok", sspid="")
        self.assertEqual(calls, [])

    def test_expired_token_raises_credential_expired(self):
        with mock.patch.object(Q, "call",
                              lambda *a, **k: {"status": "0", "msg": "请先登录"}):
            with self.assertRaises(Q.CredentialExpired):
                Q.run({}, access_token="tok", sspid="1")

    def test_dry_run_only_reads(self):
        info = _info(_day(3, resign=True, task={"taskId": 9}), resign_num=2)
        calls = []
        with mock.patch.object(Q, "call",
                              lambda s, m, p, b=None: (calls.append((m, p)), 
                                                       {"status": "1", "data": info})[1]):
            res = Q.run({}, access_token="tok", sspid="", dry_run=True)
        self.assertEqual(calls, [("GET", Q.P_INFO)])
        self.assertEqual(res["resign_done"], 0)

    def test_unknown_resign_failure_stops_after_first(self):
        info = _info(_day(2, resign=True, task={"taskId": 1}),
                     _day(3, resign=True, task={"taskId": 2}), resign_num=2)
        after = _info(_day(2, resign=True, task={"taskId": 1}),
                      _day(3, resign=True, task={"taskId": 2}),
                      _day(4, signed=True), resign_num=2)
        res, calls = self._run([
            {"status": "1", "msg": "ok", "data": info},
            {"status": "1", "msg": "ok", "data": None},
            {"status": "1", "msg": "ok", "data": after},
            {"status": "0", "msg": "活动太火爆", "data": None},
            {"status": "1", "msg": "ok", "data": after},
        ])
        self.assertEqual(res["resign_done"], 0)
        self.assertEqual(len([c for c in calls if c[1] == Q.P_RESIGN]), 1)


class TransportTest(unittest.TestCase):
    """真实 requests 打到本机合成服务：验证 URL、Cookie、JSON 体，不触外网。"""

    def test_sign_request_shape_and_cookie(self):
        records = []
        state = {"info_calls": 0}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, obj):
                b = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                records.append(("GET", self.path, self.headers.get("Cookie"), None))
                state["info_calls"] += 1
                signed = state["info_calls"] > 1
                self._send({"status": "1", "msg": "ok",
                            "data": _info(_day(1, signed=signed), resign_num=0)})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                records.append(("POST", self.path, self.headers.get("Cookie"), body))
                self._send({"status": "1", "msg": "ok", "data": None})

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with mock.patch.object(Q, "API", f"http://127.0.0.1:{srv.server_port}"), \
                    mock.patch.object(Q.time, "sleep", lambda *_: None):
                res = Q.run({}, access_token="synthetic-token-abcdef",
                            sspid="54321", resign=False)
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertTrue(res["today_signed"])
        self.assertEqual([r[0] for r in records], ["GET", "POST", "GET"])
        self.assertEqual(records[0][1], Q.P_INFO)
        self.assertIn("access_token=synthetic-token-abcdef", records[0][2])
        self.assertEqual(records[1][1], Q.P_SIGN)
        self.assertEqual(records[1][3], {"sspid": "54321"})


class RunAllIntegrationTest(unittest.TestCase):
    def tearDown(self):
        run_all._CREDENTIAL_OBSERVATIONS.clear()
        run_all._CREDENTIAL_SKIPS.clear()

    def test_credential_key_is_independent_from_qwhd(self):
        key = run_all._credential_key(Path("cmcc_qqt.py"), Path("configs/x.json"))
        self.assertIn("qqt:access_token", key)

    def test_expiry_not_marked_as_account_dead(self):
        with tempfile.TemporaryDirectory() as td:
            conf = Path(td) / "x.json"
            conf.write_text("{}", encoding="utf-8")
            proc = mock.Mock(returncode=1,
                             stdout='@@RESULT {"plat": "qqt", "token": "expired"}',
                             stderr="access_token 失效，请重新抓包更新凭证")
            with mock.patch.object(run_all.subprocess, "run", return_value=proc), \
                    mock.patch.object(run_all, "_set_dead") as set_dead, \
                    mock.patch.object(run_all, "known_dead", return_value=False):
                name, ok, _sec, _text = run_all.run_script(
                    Path("cmcc_qqt.py"), conf, [], 10)
        self.assertFalse(ok)
        set_dead.assert_not_called()
        self.assertEqual(list(run_all._CREDENTIAL_OBSERVATIONS.values()), [name])

    def test_qwhd_dead_marker_does_not_skip_qqt(self):
        with tempfile.TemporaryDirectory() as td:
            conf = Path(td) / "x.json"
            conf.write_text("{}", encoding="utf-8")
            proc = mock.Mock(returncode=0, stdout="", stderr="")
            with mock.patch.object(run_all.subprocess, "run", return_value=proc) as run, \
                    mock.patch.object(run_all, "known_dead", return_value=True), \
                    mock.patch.object(run_all, "_set_dead"):
                run_all.run_script(Path("cmcc_qqt.py"), conf, [], 10)
        run.assert_called_once()


@mock.patch.dict(__import__("os").environ, {"CMCC_ENABLE_WIP": "*"})
class MainAndRunAllTest(unittest.TestCase):
    def _main(self, argv, cfg=None, run_side=None):
        buf = io.StringIO()
        patches = [mock.patch.object(Q, "load_json", lambda *a, **k: cfg or {}),
                   mock.patch.object(sys, "argv", ["cmcc_qqt.py"] + argv)]
        if run_side is not None:
            patches.append(mock.patch.object(Q, "run", run_side))
        with redirect_stdout(buf):
            for p in patches:
                p.start()
            try:
                rc = Q.main()
            finally:
                for p in reversed(patches):
                    p.stop()
        return rc, buf.getvalue()

    def test_missing_credential_skips_without_error(self):
        rc, out = self._main([])
        self.assertEqual(rc, 0)
        self.assertIn("未配置 qqt_access_token", out)
        self.assertEqual(run_all.parse_result(out).get("token"), "missing")

    def test_normal_account_config_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            conf = Path(td) / "normal.json"
            conf.write_text("{}", encoding="utf-8")
            run = mock.Mock()
            rc, out = self._main(["--config", str(conf)],
                                 cfg={"account_type": "normal",
                                      "qqt_access_token": "tok"},
                                 run_side=run)
        self.assertEqual(rc, 1)
        run.assert_not_called()
        self.assertIn("不是全球通", out)
        self.assertEqual(run_all.parse_result(out).get("token"), "blocked")

    def test_expired_is_recognised_by_run_all(self):
        rc, out = self._main(["--token", "x", "--sspid", "1"],
                             run_side=mock.Mock(side_effect=Q.CredentialExpired(
                                 "access_token 失效，请重新抓包更新凭证")))
        self.assertEqual(rc, 1)
        self.assertTrue(run_all.credential_dead(out))

    def test_ok_result_is_recognised_as_recovered(self):
        rc, out = self._main(["--token", "x", "--sspid", "1"], run_side=mock.Mock(
            return_value={"plat": "qqt", "token": "ok", "today_signed": True,
                          "resign_done": 0, "reSignNum": 0}))
        self.assertEqual(rc, 0)
        self.assertTrue(run_all._credential_recovered(Path("cmcc_qqt.py"), out))

    def test_env_and_har_precedence(self):
        # 命令行 > 环境变量 > 配置 > HAR；这里验证配置优先于 HAR
        har = {"access_token": "from_har", "sspid": "99999"}
        with mock.patch.object(Q, "har_credentials", lambda p: har), \
                mock.patch.object(Q, "run", mock.Mock(return_value={
                    "plat": "qqt", "token": "ok"})) as run:
            rc, _ = self._main(["--har", "x.har"],
                               cfg={"account_type": "global",
                                    "qqt_access_token": "from_cfg"})
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_args.kwargs["access_token"], "from_cfg")
        self.assertEqual(run.call_args.kwargs["sspid"], "99999")


if __name__ == "__main__":
    unittest.main()
