# -*- coding: utf-8 -*-
"""福建「天天打卡」（cmcc_fj_clock）：状态机门禁、dry-run、只打一次、回读确认。

全部合成数据 + mock HTTP，不触网、不读真实配置、不把凭证写进仓库。
"""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_fj_clock as F  # noqa: E402


def _ok(data=None):
    return {"ok": True, "code": "0000", "msg": "成功", "data": data}


def _fail(code, msg=""):
    return {"ok": False, "code": code, "msg": msg, "data": None}


def _open(status, key="k-1", days=2):
    return {"activated": True, "dailyCheckInStatus": status, "key": key,
            "clockedDays": days, "totalDays": 7, "remainingDays": 7 - days,
            "endDate": "2026-12-31", "prizeTypeName": "话费券"}


CFG = {"phone": "13800001234", "fj_clock_bearer_token": "t" * 36}


class StatusTest(unittest.TestCase):
    def test_query_status_reads_fields_and_masks_phone(self):
        with mock.patch.object(F, "api_post", return_value=_ok(_open(1))) as post, \
             mock.patch.object(F, "api_get", return_value=_ok(1)) as get:
            st = F.query_status(CFG)
        self.assertTrue(st["ok"] and st["activated"])
        self.assertEqual(st["status"], 1)
        self.assertEqual(st["clocked_days"], 2)
        self.assertEqual(st["activity_status"], 1)
        self.assertEqual(st["phone_tail"], "1234")
        self.assertNotIn("13800001234", json.dumps(F._public(st)))
        self.assertTrue(post.call_args.args[1].endswith("/openRecord/checkOpen"))
        self.assertIn("appId", post.call_args.kwargs["body"])
        self.assertIn("timestamp", post.call_args.kwargs["body"])
        self.assertTrue(get.call_args.args[1].endswith("/common/getActivityStatus"))

    def test_missing_token_skips_without_request(self):
        with mock.patch.object(F, "api_post") as post:
            st = F.query_status({"phone": "13900005678"})
        self.assertTrue(st["skipped"])
        post.assert_not_called()

    def test_401_raises_credential_expired(self):
        with mock.patch.object(F, "api_post", return_value=_fail("401", "未登陆")):
            with self.assertRaises(F.CredentialExpired):
                F.query_status(CFG)


class RunTest(unittest.TestCase):
    def test_activated_false_skips_everything(self):
        data = {"activated": False, "dailyCheckInStatus": None}
        with mock.patch.object(F, "api_post", return_value=_ok(data)) as post, \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            lines, payload = F.run(CFG, dry_run=False)
        self.assertEqual(post.call_count, 1, "未开通时只查一次，不打不领")
        self.assertTrue(payload["skipped"])
        self.assertTrue(any("未开通" in l for l in lines))

    def test_dry_run_never_writes(self):
        with mock.patch.object(F, "api_post", return_value=_ok(_open(1))) as post, \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            lines, _ = F.run(CFG, dry_run=True)
        self.assertEqual(post.call_count, 1, "dry-run 只能有 checkOpen")
        self.assertTrue(any("dry-run" in l for l in lines))

    def test_clock_once_then_reads_back(self):
        seq = [_ok(_open(1)), _ok({"dailyCheckInStatus": 2}), _ok(_open(2))]
        with mock.patch.object(F, "api_post", side_effect=seq) as post, \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            lines, payload = F.run(CFG, dry_run=False)
        self.assertEqual(post.call_count, 3, "打卡一次后回读，不重复打")
        call = post.call_args_list[1]
        self.assertTrue(call.args[1].endswith("/record/doClockIn"))
        self.assertEqual(call.kwargs["body"]["key"], "k-1")
        self.assertEqual(payload["status"], 2)
        self.assertTrue(any("上报成功" in l for l in lines))

    def test_no_key_does_not_post(self):
        with mock.patch.object(F, "api_post", side_effect=[_ok(_open(1, key=""))]) as post, \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            lines, _ = F.run(CFG, dry_run=False)
        self.assertEqual(post.call_count, 1)
        self.assertTrue(any("没返回 key" in l for l in lines))

    def test_clock_failure_stops_without_retry(self):
        seq = [_ok(_open(1)), _fail("5001", "系统繁忙")]
        with mock.patch.object(F, "api_post", side_effect=seq) as post, \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            lines, _ = F.run(CFG, dry_run=False)
        self.assertEqual(post.call_count, 2)
        self.assertTrue(any("上报失败" in l for l in lines))
        self.assertTrue(any("5001" in l for l in lines))

    def test_unclaimed_cards_are_claimed_once(self):
        seq = [_ok(_open(5)), _ok({"success": True}), _ok(_open(2))]
        with mock.patch.object(F, "api_post", side_effect=seq) as post, \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            lines, payload = F.run(CFG, dry_run=False)
        self.assertTrue(post.call_args_list[1].args[1].endswith("/card/receiveUnclaimed"))
        self.assertEqual(post.call_count, 3)
        self.assertTrue(any("已领取" in l for l in lines))
        self.assertEqual(payload["status"], 2)

    def test_next_round_only_when_asked(self):
        with mock.patch.object(F, "api_post", side_effect=[_ok(_open(4))]) as post, \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            F.run(CFG, dry_run=False)
        self.assertEqual(post.call_count, 1, "没开 --next-round 不能动轮次")

        seq = [_ok(_open(4)), _ok({"canOpenNextRound": 1}), _ok(_open(1))]
        with mock.patch.object(F, "api_post", side_effect=seq) as post, \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            lines, _ = F.run(CFG, dry_run=False, next_round=True)
        self.assertTrue(post.call_args_list[1].args[1].endswith("/openRecord/checkNextRound"))
        self.assertTrue(any("已开启下一轮" in l for l in lines))

    def test_next_round_refused_by_server(self):
        seq = [_ok(_open(4)), _ok({"canOpenNextRound": 0})]
        with mock.patch.object(F, "api_post", side_effect=seq), \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            lines, _ = F.run(CFG, dry_run=False, next_round=True)
        self.assertEqual(len(seq), 2)
        self.assertTrue(any("未允许" in l for l in lines))

    def test_key_never_leaks_into_payload(self):
        """checkOpen 里的 key 是打卡凭证，只能留在内存，不能进日志/结果。"""
        with mock.patch.object(F, "api_post", return_value=_ok(_open(1))), \
             mock.patch.object(F, "api_get", return_value=_ok(1)):
            lines, payload = F.run(CFG, dry_run=True)
        blob = json.dumps(payload, ensure_ascii=False) + "\n".join(lines)
        self.assertNotIn("k-1", blob)
        self.assertNotIn("_key", payload)


class BearerTest(unittest.TestCase):
    def test_priority_order(self):
        self.assertEqual(F.bearer_of({"fj_clock_bearer_token": "clock-token-123456"}), "clock-token-123456")
        self.assertEqual(F.bearer_of({"cut_bearer_token": "cut-token-123456"}), "cut-token-123456")
        self.assertEqual(F.bearer_of({"bearer_token": "bass-token-123456"}), "bass-token-123456")
        self.assertEqual(F.bearer_of({}, {"bearer": "har-token-123456"}), "har-token-123456")
        self.assertEqual(F.bearer_of({}, cli_token="cli-token-123456"), "cli-token-123456")
        self.assertEqual(F.bearer_of({"cut_bearer_token": "xxxxxxxx"}), "")

    def test_har_credentials_reused_from_cut(self):
        """打卡和砍价共用一份 HAR 提取逻辑，避免两套解析漂移。"""
        from cmcc_cut import har_credentials as cut_har
        self.assertIs(F.har_credentials, cut_har)


@mock.patch.dict(__import__("os").environ, {"CMCC_ENABLE_WIP": "*"})
class RunAllTest(unittest.TestCase):
    """批量运行器里的注册项：平台、脚本、账号筛选、只跑打卡。"""

    def test_platform_registered(self):
        import run_all as R
        p = R.PLATFORMS["fjclock"]
        self.assertEqual(p["script"].name, "cmcc_fj_clock.py")
        self.assertTrue((_ROOT / "cmcc_fj_clock.py").exists())
        self.assertEqual(p["dir"].name, "configs_fj")

    def test_select_accepts_clock_or_cut_bearer(self):
        import run_all as R
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "a.json").write_text(json.dumps({"fj_clock_bearer_token": "t1"}), encoding="utf-8")
            (base / "b.json").write_text(json.dumps({"cut_bearer_token": "t2"}), encoding="utf-8")
            (base / "c.json").write_text(json.dumps({"phone": "138"}), encoding="utf-8")
            got = [x.name for x in R.select_fj_clock_confs(sorted(base.glob("*.json")))]
        self.assertEqual(got, ["a.json", "b.json"])

    def test_batch_run_only_touches_fj_clock(self):
        import run_all as R
        calls = []

        def fake_run_script(script, conf, args, timeout, *a, **kw):
            calls.append((script.name, list(args)))
            return conf.stem, True, 1.0, '@@RESULT {"plat":"fjclock","token":"ok","ok":true}'

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs_fj").mkdir()
            (base / "configs_fj" / "3239.json").write_text(
                json.dumps({"phone": "13800001234", "fj_clock_bearer_token": "t" * 36}),
                encoding="utf-8")
            (base / "cmcc_fj_clock.py").write_text("", encoding="utf-8")
            with mock.patch.object(R, "run_script", side_effect=fake_run_script), \
                 mock.patch.object(R, "BASE", base), \
                 mock.patch.dict(R.PLATFORMS, {"fjclock": {
                     **R.PLATFORMS["fjclock"], "dir": base / "configs_fj",
                     "script": base / "cmcc_fj_clock.py"}}), \
                 mock.patch.object(sys, "argv",
                                   ["run_all.py", "--platform", "none",
                                    "--fj-clock", "--dry-run"]):
                R.main()
        self.assertEqual([n for n, _ in calls], ["cmcc_fj_clock.py"])
        self.assertIn("--dry-run", calls[0][1])


if __name__ == "__main__":
    unittest.main()
