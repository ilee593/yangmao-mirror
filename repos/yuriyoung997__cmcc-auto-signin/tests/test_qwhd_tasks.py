"""全国签到侧的任务完成数：任务函数计数 → res["tasks"] → bump_daily 入账。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_extra as X  # noqa: E402
import dashboard  # noqa: E402
import stats_store  # noqa: E402


class ApplyQwhdTasksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def _acc(self):
        return dashboard.load_stats()["accounts"]["k1"] if "accounts" in dashboard.load_stats() \
            else dashboard.load_stats()["k1"]

    def test_tasks_counted_without_flow_or_sign(self):
        dashboard._apply_qwhd_result("k1", {"plat": "qwhd", "today_signed": False,
                                            "flow_mb": 0, "tasks": 3})
        a = self._acc()
        self.assertEqual(a["history"][-1]["tasks"], 3)
        self.assertEqual(a["history"][-1]["flow_mb"], 0)
        self.assertEqual(a["tasks_done_total"], 3)
        self.assertEqual(dashboard._month_sums(a)["tasks_month"], 3)

    def test_flow_and_tasks_bump_once(self):
        with mock.patch.object(stats_store, "bump_daily") as bd:
            dashboard._apply_qwhd_result("k1", {"today_signed": True, "flow_mb": 100,
                                                "tasks": 2})
        bd.assert_called_once_with("k1", flow_mb=100.0, tasks=2)
        dashboard._apply_qwhd_result("k1", {"today_signed": True, "flow_mb": 100, "tasks": 2})
        a = self._acc()
        self.assertEqual(a["history"][-1]["flow_mb"], 100.0)
        self.assertEqual(a["history"][-1]["tasks"], 2)
        self.assertEqual(a["flow_mb_total"], 100.0)
        self.assertEqual(a["tasks_done_total"], 2)

    def test_flow_not_counted_when_unsigned_and_no_bump_when_empty(self):
        with mock.patch.object(stats_store, "bump_daily") as bd:
            dashboard._apply_qwhd_result("k1", {"today_signed": False, "flow_mb": 50})
            bd.assert_not_called()
            dashboard._apply_qwhd_result("k1", {"today_signed": False, "flow_mb": 50,
                                                "tasks": 1})
        bd.assert_called_once_with("k1", flow_mb=0.0, tasks=1)


def _no_sleep():
    return mock.patch.object(X.time, "sleep", lambda *_: None)


class TaskCounterTest(unittest.TestCase):
    def test_mark_tasks(self):
        def api(s, ref, method, path, body=None):
            if path.endswith("taskList"):
                return {"data": {"tasks": [
                    {"taskId": "1", "status": 0}, {"taskId": "2", "status": 0},
                    {"taskId": "3", "status": 0}, {"taskId": "4", "status": 1}]}}
            if path.endswith("taskInfo"):
                return {"data": {}}
            if path.endswith("finishTask"):
                return {"code": "SUCCESS" if body["taskId"] != "3" else "FAIL",
                        "msg": "第三方"}
            return {"code": "SUCCESS", "data": {"awardNum": 1}}
        with mock.patch.object(X, "api_call", api), _no_sleep():
            c = {}
            X.run_mark_tasks(None, "r", None, True, c)
            self.assertEqual(c.get("done", 0), 0)
            c = {}
            X.run_mark_tasks(None, "r", None, False, c)
            self.assertEqual(c["done"], 2)  # 失败跳过的不计

    def test_diy_tasks(self):
        state = {"done": set()}

        def api(s, ref, method, path, body=None):
            if method == "POST":
                if not path.endswith("/b"):
                    state["done"].add(path.rsplit("/", 1)[1])
                return {"code": "SUCCESS"}
            return {"code": "SUCCESS", "data": [
                {"taskId": t, "taskStage": "DONE" if t in state["done"] else "UNDO"}
                for t in ("a", "b", "c")]}
        with mock.patch.object(X, "api_call", api), _no_sleep():
            c = {}
            X.run_diy_tasks(None, "r", "comp", True, c)
            self.assertEqual(c.get("done", 0), 0)
            c = {}
            X.run_diy_tasks(None, "r", "comp", False, c)
            self.assertEqual(c["done"], 2)  # b 的 finish 未生效，不计

    def test_video_day(self):
        q = {"n": 2}

        def api(s, ref, method, path, body=None):
            return {"code": "SUCCESS", "data": {}}

        def vt(data):
            return [{"name": "v"}] * q["n"]

        def complete(*a, **k):
            q["n"] -= 1
            return True, "完成"
        with mock.patch.object(X, "api_call", api), mock.patch.object(X, "_video_tasks", vt), \
                mock.patch.object(X, "open_cmlive_session", lambda *a: ("cs", "jwt")), \
                mock.patch.object(X, "video_remain", lambda *a: 0), \
                mock.patch.object(X, "_complete_video_task", complete), _no_sleep():
            c = {}
            X.run_video_day(None, "r", True, c)
            self.assertEqual(c.get("done", 0), 0)
            c = {}
            X.run_video_day(None, "r", False, c)
            self.assertEqual(c["done"], 2)

    def test_run_games_sums_diy_and_video(self):
        acts = {"x": {"name": "X", "entry": "e", "sign": None, "task_component": "c",
                      "video_day": True}}

        def diy(s, r, comp, dry, counter=None):
            X._bump(counter, 2)
            return "d"

        def vid(s, r, dry, counter=None):
            X._bump(counter, 1)
            return "v"
        with mock.patch.object(X, "ACTS", acts), \
                mock.patch.object(X, "exchange_session", lambda *a: (None, "r")), \
                mock.patch.object(X, "ActConfig", lambda *a: None), \
                mock.patch.object(X, "run_diy_tasks", diy), \
                mock.patch.object(X, "run_video_day", vid), _no_sleep():
            c = {}
            X.run_games(object(), False, c)
        self.assertEqual(c["done"], 3)


class OpenFinishRoutingTest(unittest.TestCase):
    """open_finish_task 按 jumpUrl 目标站路由，且 taskToken 来源正确。"""

    def test_no_token_returns_false(self):
        with mock.patch.object(X, "_cmlive_open_finish") as cm, \
                mock.patch.object(X, "_hlwyxhd_open_finish") as hl:
            self.assertFalse(
                X.open_finish_task(None, "r", {"jumpUrl": "https://v.cmcc-cs.cn/x"}))
            cm.assert_not_called()
            hl.assert_not_called()

    def test_routes_cmlive(self):
        ju = "https://v.cmcc-cs.cn/cmlive/live/room?id=1"
        with mock.patch.object(X, "_cmlive_open_finish", return_value=True) as cm, \
                mock.patch.object(X, "_hlwyxhd_open_finish") as hl:
            ok = X.open_finish_task(None, "r", {"jumpUrl": ju}, "T")
        self.assertTrue(ok)
        cm.assert_called_once_with(None, "r", ju, "T")
        hl.assert_not_called()

    def test_routes_hlwyxhd(self):
        ju = "https://wx.10086.cn/hlwyxhdhub/act-wedrecharge/index.html"
        with mock.patch.object(X, "_cmlive_open_finish") as cm, \
                mock.patch.object(X, "_hlwyxhd_open_finish", return_value=True) as hl:
            ok = X.open_finish_task(None, "r", {"jumpUrl": ju}, "T")
        self.assertTrue(ok)
        hl.assert_called_once_with(None, "r", "T")
        cm.assert_not_called()

    def test_token_falls_back_to_jumpurl(self):
        with mock.patch.object(X, "_hlwyxhd_open_finish", return_value=True) as hl:
            X.open_finish_task(
                None, "r", {"jumpUrl": "https://wx.10086.cn/x?taskToken=ABC"}, "")
        hl.assert_called_once_with(None, "r", "ABC")


class MarkHandshakeTaskTest(unittest.TestCase):
    """握手型 mark 任务：不调 finishTask，握手成功即可领奖。"""

    def test_handshake_task_skips_finish_task(self):
        calls = []

        def api(s, ref, method, path, body=None):
            calls.append((path, body))
            if path.endswith("taskList"):
                return {"data": {"tasks": [
                    {"taskId": "9", "status": 0, "taskName": "看直播",
                     "jumpUrl": "https://v.cmcc-cs.cn/cmlive/live/room?id=1"}]}}
            if path.endswith("taskInfo"):
                return {"data": {"taskType": "10", "taskToken": "TK", "scanTime": 0}}
            if path.endswith("getTaskAward"):
                return {"code": "SUCCESS", "data": {"awardNum": "1"}}
            return {"code": "FAIL", "msg": "x"}

        with mock.patch.object(X, "api_call", api), \
                mock.patch.object(X, "open_finish_task", return_value=True) as of, _no_sleep():
            c = {}
            X.run_mark_tasks(None, "r", object(), False, c)
        self.assertEqual(c["done"], 1)
        of.assert_called_once()
        self.assertTrue(any(p.endswith("getTaskAward") for p, _ in calls))
        self.assertFalse(any(p.endswith("finishTask") for p, _ in calls))

    def test_handshake_failure_counts_skipped(self):
        def api(s, ref, method, path, body=None):
            if path.endswith("taskList"):
                return {"data": {"tasks": [
                    {"taskId": "9", "status": 0, "taskName": "看直播",
                     "jumpUrl": "https://v.cmcc-cs.cn/cmlive/live/room?id=1"}]}}
            if path.endswith("taskInfo"):
                return {"data": {"taskType": "10", "taskToken": "TK", "scanTime": 0}}
            return {"code": "SUCCESS", "data": {}}

        with mock.patch.object(X, "api_call", api), \
                mock.patch.object(X, "open_finish_task", return_value=False), _no_sleep():
            c = {}
            out = X.run_mark_tasks(None, "r", object(), False, c)
        self.assertNotIn("done", c)
        self.assertIn("跳过 1", out)


class CmliveHandshakeBodyTest(unittest.TestCase):
    """cmlive advert/signIn 握手 body 形状对齐 2026-12-06 HAR。"""

    def test_open_finish_success(self):
        seq = []

        def post(cs, jwt, path, body, ref):
            seq.append((path, body))
            if path.endswith("getOneTaskInfo"):
                return {"rtnCode": "0", "object": {
                    "code": "SUCCESS", "data": {"cToken": "CT", "scanTime": 5}}}
            return {"rtnCode": "0", "object": {"code": "SUCCESS", "data": True}}

        with mock.patch.object(X, "open_cmlive_session", lambda *a: ("cs", "jwt")), \
                mock.patch.object(X, "cmlive_post", post), _no_sleep():
            ok = X._cmlive_open_finish(
                None, "r", "https://v.cmcc-cs.cn/cmlive/live/room?id=1", "TK")
        self.assertTrue(ok)
        self.assertTrue(seq[0][0].endswith("advert/signIn/getOneTaskInfo"))
        self.assertEqual(seq[0][1], {"taskToken": "TK"})
        self.assertTrue(seq[1][0].endswith("advert/signIn/openFinish"))
        self.assertEqual(seq[1][1], {"cToken": "CT"})

    def test_open_finish_no_ctoken(self):
        def post(cs, jwt, path, body, ref):
            return {"rtnCode": "0", "object": {"code": "SUCCESS", "data": {}}}

        with mock.patch.object(X, "open_cmlive_session", lambda *a: ("cs", "jwt")), \
                mock.patch.object(X, "cmlive_post", post), _no_sleep():
            self.assertFalse(X._cmlive_open_finish(None, "r", "u", "TK"))


class HlwyxhdHandshakeBodyTest(unittest.TestCase):
    """hlwyxhdhub open/_pub 握手 body 形状。"""

    def test_open_finish_success(self):
        seq = []

        def api(s, ref, method, path, body=None):
            seq.append((path, body))
            if path.endswith("getOneTaskInfo"):
                return {"code": "SUCCESS", "data": {"cToken": "CT", "scanTime": 5}}
            return {"code": "SUCCESS"}

        with mock.patch.object(X, "api_call", api), _no_sleep():
            ok = X._hlwyxhd_open_finish(None, "r", "TK")
        self.assertTrue(ok)
        self.assertTrue(seq[0][0].endswith("open/_pub/task/getOneTaskInfo"))
        self.assertEqual(seq[0][1], {"jtToken": "TK"})
        self.assertTrue(seq[1][0].endswith("open/_pub/task/openFinish"))
        self.assertEqual(seq[1][1], {"cToken": "CT"})


if __name__ == "__main__":
    unittest.main()
