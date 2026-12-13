"""组团共签（cmcc_groupmark.py）回归测试。

邀请码格式、接口路径、状态码都来自 2026-11-29 抓包与页面 JS，不发真实网络请求。
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离真实全局配置

import cmcc_groupmark as G  # noqa: E402


CODE = "uONra-37_DLcPMmST7_ck4KWFVBQgVLAlLy4FGIszZI="
SHARE_URL = (
    "https://h.app.coc.10086.cn/activity/transit/transferDownload.html"
    "?targetUrl=https%3A%2F%2Fwx.10086.cn%2Fqwhdhub%2Fqwhdmark%2F1021122301"
    "%3FgroupMarkCode%3DuONra-37_DLcPMmST7_ck4KWFVBQgVLAlLy4FGIszZI%253D"
)


class TestExtractCode(unittest.TestCase):
    def test_from_share_url(self):
        result = {"data": {"shareUrl": SHARE_URL}}
        self.assertEqual(G.extract_code(result), CODE)

    def test_direct_group_code(self):
        result = {"data": {"shareUrl": f"https://wx.10086.cn/x?groupMarkCode={CODE}"}}
        self.assertEqual(G.extract_code(result), CODE)

    def test_no_share_url(self):
        self.assertEqual(G.extract_code({"data": {}}), "")
        self.assertEqual(G.extract_code({}), "")


class TestApi(unittest.TestCase):
    def test_join_payload(self):
        with mock.patch.object(G, "api_call", return_value={"code": "SUCCESS"}) as call:
            G.join_group(mock.Mock(), "ref", CODE)
        call.assert_called_once_with(mock.ANY, "ref", "POST", G.GROUP_JOIN,
                                     {"token": CODE})

    def test_join_requires_code(self):
        with self.assertRaises(ValueError):
            G.join_group(mock.Mock(), "ref", "")

    def test_status_uses_post(self):
        with mock.patch.object(G, "api_call", return_value={}) as call:
            G.group_status(mock.Mock(), "ref")
        call.assert_called_once_with(mock.ANY, "ref", "POST", G.GROUP_STATUS)

    def test_claim_uses_post(self):
        with mock.patch.object(G, "api_call", return_value={}) as call:
            G.claim_award(mock.Mock(), "ref")
        call.assert_called_once_with(mock.ANY, "ref", "POST", G.GROUP_AWARD)


class TestState(unittest.TestCase):
    def test_save_and_joined(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(G, "STATE_FILE", Path(d) / "state.json"):
                G.save_code(CODE, "4167")
                state = G.load_state()
                self.assertEqual(state["code"], CODE)
                self.assertEqual(state["owner"], "4167")
                G.mark_joined("9243")
                self.assertTrue(G.load_state()["members"]["9243"])

    def test_old_month_state_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            path.write_text(json.dumps({"month": "202001", "code": "old"}), encoding="utf-8")
            with mock.patch.object(G, "STATE_FILE", path):
                self.assertEqual(G.load_state(), {})


class TestFlow(unittest.TestCase):
    def cfg(self):
        cfg = mock.Mock()
        cfg.phone = "13800138000"
        return cfg

    def test_status_output(self):
        result = {"code": "SUCCESS", "data": {
            "status": 0, "shareUrl": SHARE_URL,
            "baseConfig": {"totalMarkTimes": 35, "minMemberNum": 2,
                           "maxMemberNum": 5, "expectPrizeName": "5元话费"},
        }}
        lines = G.status_line(result)
        self.assertTrue(any("5元话费" in line for line in lines))

    def test_dry_run_does_not_join(self):
        with mock.patch.object(G, "_session", return_value=(mock.Mock(), "ref")), \
             mock.patch.object(G, "group_status", return_value={"code": "SUCCESS", "data": {}}), \
             mock.patch.object(G, "join_group") as join, \
             mock.patch.object(G, "load_state", return_value={"code": CODE}):
            lines = G.run_one(self.cfg(), "join", True)
        join.assert_not_called()
        self.assertTrue(any("dry-run" in line for line in lines))

    def test_join_success_marks_member(self):
        with mock.patch.object(G, "_session", return_value=(mock.Mock(), "ref")), \
             mock.patch.object(G, "group_status", return_value={"code": "SUCCESS", "data": {}}), \
             mock.patch.object(G, "join_group", return_value={"code": "SUCCESS"}), \
             mock.patch.object(G, "load_state", return_value={"code": CODE}), \
             mock.patch.object(G, "mark_joined") as marked:
            lines = G.run_one(self.cfg(), "join", False)
        marked.assert_called_once_with("8000")
        self.assertTrue(any("入团成功" in line for line in lines))

    def test_join_have_group_message(self):
        with mock.patch.object(G, "_session", return_value=(mock.Mock(), "ref")), \
             mock.patch.object(G, "group_status", return_value={"code": "SUCCESS", "data": {}}), \
             mock.patch.object(G, "join_group",
                               return_value={"code": "FAILED", "status": "HAVE_GROUP"}), \
             mock.patch.object(G, "load_state", return_value={"code": CODE}):
            lines = G.run_one(self.cfg(), "join", False)
        self.assertTrue(any("不可重复入团" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
