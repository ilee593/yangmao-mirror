# -*- coding: utf-8 -*-
"""周三充值日：手动打卡任务（taskType=5）补签。

2026-12-03 16:02 抓包实证：isTodaySign=0 时上报
signFinishTask{"taskId":"ljdk2"} 后回读 isTodaySign=1。
老号 llym（浏览签到活动页面）通常早已 status=2，只报 llym 签不上，
所以 llym 之后还要补一个「手动参与打卡」任务。

全部合成数据 + 假会话，不触网。
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_wed as W  # noqa: E402


class FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class FakeWed:
    """按 taskId 推进签到态：只有 ljdk* 能把 isTodaySign 置 1。"""

    def __init__(self, signed="0", tasks=None):
        self.signed = signed
        self.tasks = tasks if tasks is not None else [
            {"taskId": "llym", "title": "浏览签到活动页面", "status": 2, "taskType": "5"},
            {"taskId": "ljdk2", "title": "参与周三充值日活动，手动参与打卡",
             "status": 0, "taskType": "5", "order": 2, "addDrawTimes": 1},
            {"taskId": "ljdk4", "title": "参与周三充值日活动，手动参与打卡",
             "status": 0, "taskType": "5", "order": 4, "addDrawTimes": 1},
            {"taskId": "czhf", "title": "单笔充值1元及以上", "status": 0, "taskType": "3"},
        ]
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json))
        if url.endswith("querySignActInfo"):
            return FakeResp({"code": "0", "msg": "success", "data": {
                "isTodaySign": self.signed, "signTimes": "1", "taskList": self.tasks}})
        if url.endswith("signFinishTask"):
            if str(json.get("taskId", "")).startswith("ljdk"):
                self.signed = "1"
                for t in self.tasks:
                    if t["taskId"] == json["taskId"]:
                        t["status"] = 2
            return FakeResp({"code": "0", "msg": "success", "data": "success"})
        return FakeResp({"code": "0", "msg": "success", "data": {}})

    def sign_calls(self):
        return [j for u, j in self.calls if u.endswith("signFinishTask")]


def _cfg():
    from cmcc_sign import Config
    cfg = Config.__new__(Config)
    cfg.phone = "13800001234"
    cfg.app_token = "x"
    return cfg


class PendingClockTasksTest(unittest.TestCase):
    def test_only_pending_type5_in_order(self):
        tasks = [
            {"taskId": "ljdk7", "taskType": "5", "status": 0, "order": 7},
            {"taskId": "ljdk2", "taskType": "5", "status": 0, "order": 2},
            {"taskId": "llym", "taskType": "5", "status": 2, "order": 1},
            {"taskId": "czhf", "taskType": "3", "status": 0, "order": 3},
            {"taskId": "yqyh", "taskType": "2", "status": 0, "order": 4},
        ]
        got = [t["taskId"] for t in W.pending_clock_tasks(tasks)]
        self.assertEqual(got, ["ljdk2", "ljdk7"], "已完成和非 taskType=5 都要排除，按 order 升序")

    def test_manual_skip_never_returned(self):
        tasks = [{"taskId": "czhf", "taskType": "5", "status": 0, "order": 1}]
        self.assertEqual(W.pending_clock_tasks(tasks), [])

    def test_task_list_of_accepts_wrapped_dict(self):
        self.assertEqual(len(W.task_list_of({"taskList": {"taskList": [{"taskId": "a"}]}})), 1)
        self.assertEqual(W.task_list_of({}), [])
        self.assertEqual(W.task_list_of({"taskList": ["junk", {"taskId": "b"}]}), [{"taskId": "b"}])


class RunSignTest(unittest.TestCase):
    def test_llym_alone_would_miss_so_clock_task_is_used(self):
        """llym 已 status=2 时，run() 必须接着报一个手动打卡任务才签得上。"""
        fs = FakeWed(signed="0")
        with mock.patch.object(W, "exchange_session", return_value=(fs, "ref")), \
             mock.patch.object(W.time, "sleep"):
            lines = W.run(_cfg(), dry_run=False)
        self.assertEqual([j["taskId"] for j in fs.sign_calls()], ["llym", "ljdk2"],
                         "先 llym，再补一个手动打卡任务，且只补一个")
        self.assertTrue(any("终态：今日已签" in l for l in lines))

    def test_stops_after_llym_when_it_signs(self):
        fs = FakeWed(signed="0")
        # llym 一报就把 isTodaySign 置 1（部分号就是这样）
        orig = fs.post

        def post(url, json=None, **kw):
            if url.endswith("signFinishTask") and json.get("taskId") == "llym":
                fs.signed = "1"
            return orig(url, json=json, **kw)

        fs.post = post
        with mock.patch.object(W, "exchange_session", return_value=(fs, "ref")), \
             mock.patch.object(W.time, "sleep"):
            W.run(_cfg(), dry_run=False)
        self.assertEqual([j["taskId"] for j in fs.sign_calls()], ["llym"],
                         "llym 已签上就不该再多报一个")

    def test_dry_run_writes_nothing(self):
        fs = FakeWed(signed="0")
        with mock.patch.object(W, "exchange_session", return_value=(fs, "ref")), \
             mock.patch.object(W.time, "sleep"):
            lines = W.run(_cfg(), dry_run=True)
        self.assertEqual(fs.sign_calls(), [])
        self.assertTrue(any("[dry-run]" in l for l in lines))

    def test_already_signed_skips(self):
        fs = FakeWed(signed="1")
        with mock.patch.object(W, "exchange_session", return_value=(fs, "ref")), \
             mock.patch.object(W.time, "sleep"):
            lines = W.run(_cfg(), dry_run=False)
        self.assertEqual(fs.sign_calls(), [])
        self.assertTrue(any("今日已签，跳过" in l for l in lines))

    def test_no_pending_task_reports_clearly(self):
        fs = FakeWed(signed="0", tasks=[
            {"taskId": "llym", "title": "浏览签到活动页面", "status": 2, "taskType": "5"}])
        with mock.patch.object(W, "exchange_session", return_value=(fs, "ref")), \
             mock.patch.object(W.time, "sleep"):
            lines = W.run(_cfg(), dry_run=False)
        self.assertEqual([j["taskId"] for j in fs.sign_calls()], ["llym"])
        self.assertTrue(any("没有可上报的打卡任务" in l for l in lines))
        self.assertTrue(any("终态：今日未签" in l for l in lines))


if __name__ == "__main__":
    unittest.main()
