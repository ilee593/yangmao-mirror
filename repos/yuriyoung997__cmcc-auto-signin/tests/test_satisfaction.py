# -*- coding: utf-8 -*-
"""全国满意度2026：纯 mock HTTP，不触网、不写真实台账。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_satisfaction as Z  # noqa: E402


def ok(data):
    return {"code": "0000", "msg": "成功", "data": data, "success": True}


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.s = mock.Mock()

    def _resp(self, payload, status=200):
        r = mock.Mock()
        r.status_code = status
        r.json.return_value = payload
        r.raise_for_status.return_value = None
        return r

    def test_get_uses_get_and_post_uses_body(self):
        self.s.get.return_value = self._resp(ok({"hasScored": False}))
        self.assertEqual(Z.get_score_info(self.s), {"hasScored": False})
        self.assertTrue(self.s.get.call_args.args[0].endswith(Z.P_SCORE))
        self.s.post.return_value = self._resp(ok({"win": True}))
        Z.submit_score(self.s)
        body = self.s.post.call_args.kwargs["json"]
        self.assertEqual(body["appId"], 0)
        self.assertIsInstance(body["timestamp"], int)

    def test_non_zero_code_raises(self):
        self.s.get.return_value = self._resp({"code": "9999", "msg": "失败"})
        with self.assertRaises(RuntimeError):
            Z.get_score_info(self.s)

    def test_login_error_becomes_expired(self):
        self.s.get.return_value = self._resp({"code": "401", "msg": "登录失效"})
        with self.assertRaises(Z.SatisfactionExpired):
            Z.get_score_info(self.s)

    def test_http_401_becomes_expired(self):
        # 票死了时 POST 返的是 HTTP 401 + {"code":"401","msg":"未登陆"}
        # （msg 里没有「登录」两字，只能靠状态码/字段判断）
        self.s.post.return_value = self._resp({"code": "401", "msg": "未登陆"},
                                               status=401)
        with self.assertRaises(Z.SatisfactionExpired):
            Z.submit_score(self.s)


class HarBearerTest(unittest.TestCase):
    def test_extract_only_bearer_from_satisfaction(self):
        sat_url = "https://wap.fj.10086.cn/bass-cultivateGameServer/satisfaction/getScoreInfo"
        entry1 = {"request": {"url": sat_url,
                              "headers": [{"name": "Authorization",
                                           "value": "Bearer 83e7c922-1d4b-46b3-92e6-89843aa2e776"}]}}
        entry2 = {"request": {"url": "https://elsewhere/x",
                              "headers": [{"name": "Authorization",
                                           "value": "Bearer 00000000-0000-0000-0000-000000000000"}]}}
        har = {"log": {"entries": [entry1, entry2]}}
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.har"
            p.write_text(json.dumps(har), encoding="utf-8")
            self.assertEqual(Z.har_bearer(p), "83e7c922-1d4b-46b3-92e6-89843aa2e776")


class LiveBearerTest(unittest.TestCase):
    def test_picks_fj_token_by_phone(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "configs_fj"
            d.mkdir()
            (d / "a.json").write_text(json.dumps(
                {"phone": "13900005678", "bearer_token": "tok-other"}),
                encoding="utf-8")
            (d / "b.json").write_text(json.dumps(
                {"phone": "13800008000", "bearer_token": "tok-mine"}),
                encoding="utf-8")
            (d / "_device.json").write_text(json.dumps(
                {"phone": "13800008000", "bearer_token": "tok-meta"}),
                encoding="utf-8")
            with mock.patch.object(Z, "DATA_DIR", Path(td)):
                self.assertEqual(Z.live_bass_bearer({"phone": "13800008000"}),
                                 "tok-mine")
                self.assertEqual(Z.live_bass_bearer({"phone": "13800138000"}), "")
                self.assertEqual(Z.live_bass_bearer({}), "")


class RunTest(unittest.TestCase):
    def test_dry_run_no_writes(self):
        with mock.patch.object(Z, "get_score_info",
                               return_value={"hasScored": False, "guideClicked": False,
                                             "availableChance": 0, "activityEnded": False}), \
             mock.patch.object(Z, "click_guide") as g, \
             mock.patch.object(Z, "submit_score") as sub, \
             mock.patch.object(Z, "do_lottery") as draw:
            out = Z.run({"phone": "13800001234"}, bearer="b", dry_run=True)
        g.assert_not_called()
        sub.assert_not_called()
        draw.assert_not_called()
        self.assertTrue(out["dry_run"])

    def test_full_flow_records_prizes_and_draws(self):
        states = iter([
            {"hasScored": False, "guideClicked": False, "availableChance": 0},
            {"hasScored": True, "guideClicked": True, "availableChance": 1},
        ])
        with mock.patch.object(Z, "get_score_info", side_effect=lambda s: next(states)), \
             mock.patch.object(Z, "click_guide"), \
             mock.patch.object(Z, "submit_score",
                               return_value={"win": True, "prizeName": "2GB流量日包"}), \
             mock.patch.object(Z, "do_lottery",
                               side_effect=[{"win": False, "prizeName": None,
                                             "availableChance": 0}]), \
             mock.patch.object(Z.time, "sleep"), \
             mock.patch.object(Z, "record_award") as rec:
            out = Z.run({"phone": "13800001234"}, bearer="b")
        self.assertTrue(out["has_scored"])
        self.assertEqual(out["draws"], 1)
        self.assertEqual(out["prizes"], ["2GB流量日包"])
        rec.assert_called_once_with("13800001234", "满意度2026（全国）", "2GB流量日包")

    def test_ended_activity_skips(self):
        with mock.patch.object(Z, "get_score_info",
                               return_value={"activityEnded": True}):
            out = Z.run({}, bearer="b")
        self.assertTrue(out["skipped"])
        self.assertTrue(out["ended"])

    def test_missing_bearer(self):
        out = Z.run({}, bearer="")
        self.assertEqual(out["token"], "missing")


if __name__ == "__main__":
    unittest.main()
