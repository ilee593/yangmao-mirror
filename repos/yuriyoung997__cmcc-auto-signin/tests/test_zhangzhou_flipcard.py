# -*- coding: utf-8 -*-
"""漳州专属翻卡抽奖：纯 mock，不触网、不写真实配置/台账。"""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_zhangzhou as Z  # noqa: E402


class ProtocolTest(unittest.TestCase):
    def test_can_play_status(self):
        self.assertTrue(Z.can_play({"code": "CAN_PLAY"}))
        self.assertFalse(Z.can_play({"code": "CANNOT_PLAY"}))
        self.assertFalse(Z.can_play({}))

    def test_prize_only_from_success_draw(self):
        self.assertEqual(Z._prize_name({"code": "SUCCESS", "data": {"prizeName": "5GB流量包"}}),
                         "5GB流量包")
        self.assertEqual(Z._prize_name({"code": "NOT_WON", "data": None}), "")
        self.assertEqual(Z._prize_name({"code": "SUCCESS", "data": {"activityInfo": {}}}), "")


class RunTest(unittest.TestCase):
    def test_dry_run_never_draws(self):
        with mock.patch.object(Z, "open_session", return_value=("s", "ref")), \
             mock.patch.object(Z, "get_chance", return_value={"code": "CAN_PLAY"}), \
             mock.patch.object(Z, "draw") as d:
            out = Z.run(mock.Mock(phone="13800001234"), dry_run=True)
        d.assert_not_called()
        self.assertTrue(out["can_play"])

    def test_no_chance_skips(self):
        with mock.patch.object(Z, "open_session", return_value=("s", "ref")), \
             mock.patch.object(Z, "get_chance", return_value={"code": "CANNOT_PLAY"}), \
             mock.patch.object(Z, "draw") as d:
            out = Z.run(mock.Mock(phone="13800001234"))
        d.assert_not_called()
        self.assertEqual(out["draws"], 0)

    def test_draws_until_no_chance_and_records_prize(self):
        chances = iter([{"code": "CAN_PLAY"}, {"code": "CAN_PLAY"},
                        {"code": "CANNOT_PLAY"}])
        draws = iter([{"code": "SUCCESS", "data": {"prizeName": "5GB流量包"}},
                      {"code": "NOT_WON", "data": None}])
        with mock.patch.object(Z, "open_session", return_value=("s", "ref")), \
             mock.patch.object(Z, "get_chance", side_effect=lambda s, r: next(chances)), \
             mock.patch.object(Z, "draw", side_effect=lambda s, r: next(draws)), \
             mock.patch.object(Z.time, "sleep"), \
             mock.patch.object(Z, "record_award") as rec:
            out = Z.run(mock.Mock(phone="13800001234"), max_draws=5)
        self.assertEqual(out["draws"], 2)
        self.assertEqual(out["prizes"], ["5GB流量包"])
        rec.assert_called_once_with("13800001234", Z.AWARD_SOURCE, "5GB流量包", allow_dup=True)

    def test_max_draws_cap(self):
        with mock.patch.object(Z, "open_session", return_value=("s", "ref")), \
             mock.patch.object(Z, "get_chance", return_value={"code": "CAN_PLAY"}), \
             mock.patch.object(Z, "draw", return_value={"code": "NOT_WON"}), \
             mock.patch.object(Z.time, "sleep"):
            out = Z.run(mock.Mock(phone="13800001234"), max_draws=2)
        self.assertEqual(out["draws"], 2)


    def _draw_seq(self, draws, chances=None, max_draws=5):
        draws = iter(draws)
        chances = iter(chances or [{"code": "CAN_PLAY"}] * 20)
        with mock.patch.object(Z, "open_session", return_value=("s", "ref")), \
             mock.patch.object(Z, "get_chance", side_effect=lambda s, r: next(chances)), \
             mock.patch.object(Z, "draw", side_effect=lambda s, r: next(draws)), \
             mock.patch.object(Z.time, "sleep"), \
             mock.patch.object(Z, "record_award") as rec:
            out = Z.run(mock.Mock(phone="13800001234"), max_draws=max_draws)
        return out, rec

    def test_status_style_win_from_older_capture(self):
        # 11-29 的包把结果放在 status：WON / GET_PRIZE 都算中奖
        out, rec = self._draw_seq(
            [{"status": "WON", "data": {"prizeName": "1GB流量包"}},
             {"status": "GET_PRIZE", "data": {"prizeName": "5GB流量包"}}],
            [{"code": "CAN_PLAY"}, {"code": "CAN_PLAY"}, {"code": "CANNOT_PLAY"}])
        self.assertEqual(out["prizes"], ["1GB流量包", "5GB流量包"])
        self.assertEqual(rec.call_count, 2)

    def test_same_prize_twice_is_recorded_twice(self):
        out, rec = self._draw_seq(
            [{"code": "SUCCESS", "data": {"prizeName": "1GB流量包"}}] * 2,
            [{"code": "CAN_PLAY"}, {"code": "CAN_PLAY"}, {"code": "CANNOT_PLAY"}])
        self.assertEqual(out["prizes"], ["1GB流量包", "1GB流量包"])
        self.assertTrue(all(c.kwargs.get("allow_dup") for c in rec.call_args_list))

    def test_opportunity_keeps_drawing(self):
        out, rec = self._draw_seq(
            [{"status": "OPPORTUNITY"}, {"code": "NOT_WON"}],
            [{"code": "CAN_PLAY"}, {"code": "CAN_PLAY"}, {"code": "CANNOT_PLAY"}])
        self.assertEqual(out["draws"], 2)
        rec.assert_not_called()

    def test_unexpected_draw_result_stops(self):
        out, rec = self._draw_seq([{"code": "SYSTEM_BUSY", "msg": "稍后再试"},
                                   {"code": "SUCCESS", "data": {"prizeName": "不该到这"}}])
        self.assertEqual(out["draws"], 1)
        self.assertEqual(out["prizes"], [])
        rec.assert_not_called()

    def test_task_needed_does_not_draw(self):
        with mock.patch.object(Z, "open_session", return_value=("s", "ref")), \
             mock.patch.object(Z, "get_chance", return_value={"code": "CAN_DO_TASK"}), \
             mock.patch.object(Z, "draw") as d, \
             self.assertLogs("zhangzhou", "INFO") as logs:
            out = Z.run(mock.Mock(phone="13800001234"))
        d.assert_not_called()
        self.assertFalse(out["can_play"])
        self.assertIn("先做任务", "\n".join(logs.output))

    def test_outcome_classification(self):
        self.assertEqual(Z._outcome({"code": "SUCCESS"}), "win")
        self.assertEqual(Z._outcome({"status": "GET_PRIZE"}), "win")
        self.assertEqual(Z._outcome({"code": "OPPORTUNITY"}), "again")
        self.assertEqual(Z._outcome({"code": "NOT_WON"}), "lose")
        self.assertEqual(Z._outcome({"code": "ERROR"}), "error")
        self.assertEqual(Z._outcome({}), "error")


class MainTest(unittest.TestCase):
    """无人值守时的失败要收得住：非零退出 + @@RESULT 报错，不抛到 run_all。"""

    def _main(self, argv, cfg_ok=True, run=None):
        cfg = mock.Mock(validate=mock.Mock(return_value="" if cfg_ok else "缺少 app_token"))
        with mock.patch.object(sys, "argv", ["cmcc_zhangzhou.py", *argv]), \
             mock.patch.object(Z, "Config", return_value=cfg), \
             mock.patch.object(Z, "run", side_effect=run, return_value={"token": "ok"}) as r, \
             mock.patch.object(Z, "emit_result") as emit:
            code = Z.main()
        return code, r, emit

    def test_bad_config_returns_nonzero_without_running(self):
        code, r, _emit = self._main(["--config", "x.json"], cfg_ok=False)
        self.assertEqual(code, 1)
        r.assert_not_called()

    def test_exception_is_contained(self):
        code, _r, emit = self._main(["--config", "x.json"], run=RuntimeError("网络错误"))
        self.assertEqual(code, 1)
        self.assertEqual(emit.call_args.args[0]["token"], "error")

    def test_dry_run_and_cap_pass_through(self):
        code, r, emit = self._main(["--config", "x.json", "--dry-run", "--max-draws", "-3"])
        self.assertEqual(code, 0)
        self.assertEqual(r.call_args.kwargs, {"dry_run": True, "max_draws": 0})
        emit.assert_called_once()

    def test_not_gated_as_work_in_progress(self):
        import features
        self.assertFalse(features.is_wip("flipcard") or features.is_wip("zhangzhou"))

    def test_registered_with_run_all(self):
        import run_all
        p = run_all.PLATFORMS["zhangzhou"]
        self.assertEqual(Path(p["script"]).name, "cmcc_zhangzhou.py")
        self.assertEqual(p["dir"], run_all.PLATFORMS["qwhd"]["dir"])
        self.assertIn("flipcard/1026091528", Z.FLIPCARD_URL)


if __name__ == "__main__":
    unittest.main()
