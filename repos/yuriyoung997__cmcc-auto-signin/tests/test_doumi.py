"""豆苗养成记：任务列表 ID 动态取值、--no-tasks 也领签到气泡、凭证过期标记。"""

import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_doumi as D  # noqa: E402
import run_all  # noqa: E402


def _ok(data=None):
    return {"resultCode": 0, "data": data}


class TaskListIdTest(unittest.TestCase):
    def _run_do_tasks(self, tid):
        calls = []

        def fake_api(s, path, body, **kw):
            calls.append((path, body))
            return _ok([])

        with mock.patch.object(D, "api", fake_api):
            D.do_tasks(object(), tid)
        return calls[0]

    def test_uses_dynamic_id(self):
        path, body = self._run_do_tasks(77)
        self.assertEqual(path, D.P_TASK_LIST)
        self.assertEqual(body["taskListId"], 77)

    def test_falls_back_to_55(self):
        self.assertEqual(self._run_do_tasks(None)[1]["taskListId"], 55)
        self.assertEqual(self._run_do_tasks(0)[1]["taskListId"], 55)


class RunClaimTest(unittest.TestCase):
    def _run(self, do_task, home_lists):
        homes = iter(home_lists)
        claimed, task_ids = [], []

        def fake_api(s, path, body, **kw):
            if path == D.P_HOME:
                return _ok(next(homes))
            if path == D.P_GROWTH:
                return _ok({"growthValue": 10})
            if path == D.P_TASK_LIST:
                task_ids.append(body["taskListId"])
                return _ok([])
            if path == D.P_BUBBLE:
                claimed.append(body["creditsRecordId"])
                return _ok()
            return _ok([])

        with mock.patch.object(D, "login", lambda t: (object(), "tk", "138****0000")), \
                mock.patch.object(D, "api", fake_api), \
                mock.patch.object(D.time, "sleep", lambda *_: None), \
                mock.patch.object(D.random, "uniform", lambda a, b: 0), \
                mock.patch.object(D, "_common_notify", lambda *a, **k: None), \
                redirect_stdout(io.StringIO()):
            res = D.run({"app_token": "JSESSIONID=abc"}, do_task=do_task)
        return res, claimed, task_ids

    def test_no_tasks_still_claims_sign_bubble(self):
        # 第一次 home 无待领；签到后第二次 home 才出现气泡
        res, claimed, task_ids = self._run(
            False, [{"slgTaskListId": 9}, {"unreceivedCreditsVOList": [{"recordId": "r1"}]}])
        self.assertEqual(claimed, ["r1"])
        self.assertEqual(task_ids, [])
        self.assertEqual(res["credits_claimed"], 1)
        self.assertEqual(res["tasks_done"], 0)

    def test_tasks_mode_uses_home_task_list_id(self):
        res, claimed, task_ids = self._run(
            True, [{"slgTaskListId": 9}, {"unreceivedCreditsVOList": [{"recordId": "r2"}]}])
        self.assertEqual(task_ids, [9])
        self.assertEqual(claimed, ["r2"])


class CredentialMarkTest(unittest.TestCase):
    def _main_output(self, exc):
        buf = io.StringIO()
        with mock.patch.object(D, "load_json", lambda *a, **k: {"app_token": "x"}), \
                mock.patch.object(D, "run", mock.Mock(side_effect=exc)), \
                mock.patch.object(sys, "argv", ["cmcc_doumi.py"]), \
                redirect_stdout(buf):
            rc = D.main()
        return rc, buf.getvalue()

    def test_login_failure_is_recognised_by_run_all(self):
        rc, out = self._main_output(D.CredentialExpired("登录失败：x"))
        self.assertEqual(rc, 1)
        self.assertTrue(run_all.credential_dead(out))

    def test_login_raises_credential_expired(self):
        resp = mock.Mock()
        resp.json.return_value = {"code": "1", "message": "bad"}
        sess = mock.Mock()
        sess.post.return_value = resp
        with mock.patch.object(D.requests, "Session", return_value=sess):
            with self.assertRaises(D.CredentialExpired):
                D.login("t")

    def test_other_errors_not_marked_dead(self):
        _, out = self._main_output(RuntimeError("网络炸了"))
        self.assertFalse(run_all.credential_dead(out))


class DoumiDoesNotPoisonAccountTest(unittest.TestCase):
    """豆米 app_token 失效不能把整个号标成当天死号（签到靠 jwt，照常可用）。"""

    def _run(self, script_name):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "9.json"
            conf.write_text("{}", encoding="utf-8")
            res = mock.Mock(returncode=1, stdout="（app_token 失效，请重新抓包更新凭证）", stderr="")
            with mock.patch.object(run_all.subprocess, "run", return_value=res), \
                    mock.patch.object(run_all, "_set_dead") as sd, \
                    mock.patch.object(run_all, "known_dead", return_value=False), \
                    mock.patch.object(run_all, "TOKEN_DEAD_ACCOUNTS", []):
                run_all.run_script(Path(tmp) / script_name, conf, [], 5)
                return sd.called, list(run_all.TOKEN_DEAD_ACCOUNTS)

    def test_doumi_failure_does_not_mark_dead(self):
        called, dead = self._run("cmcc_doumi.py")
        self.assertFalse(called)
        self.assertEqual(dead, [])

    def test_other_script_still_marks_dead(self):
        called, dead = self._run("cmcc_sign.py")
        self.assertTrue(called)
        self.assertTrue(dead)


if __name__ == "__main__":
    unittest.main()
