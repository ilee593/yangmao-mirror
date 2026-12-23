"""回归测试：守住 2026-11-20 代码审查修掉的那批「静默失效」缺陷。

每个用例都对应一个真实 bug —— 把代码改回去就会红。
这些缺陷的共同点是「不报错、但功能没在干它声称的事」，所以只测返回值/命令/文件内容，
不去 grep 源码文本。

运行：
    python -m unittest discover -s tests -v
"""

import ast
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离真实全局配置（见 tests/_guard.py）
import cmcc_sign
import common
import cmcc_fj
import dashboard
import har_import
import run_all
import task_runner
from cmcc_platform import paths

ROOT = Path(__file__).resolve().parent.parent

try:
    import cmcc_xiaoxiaole as XXL
    HAS_CRYPTO = True
except SystemExit:          # 模块在缺 pycryptodome 时会 sys.exit(1)
    HAS_CRYPTO = False


def _fake_config_dir(tmp, name):
    d = Path(tmp) / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "1234.json").write_text(json.dumps({"phone": "13800001234"}), encoding="utf-8")
    return d


def _dashboard_status(path, *, body=b"", headers=None):
    """通过内存流测试实际 HTTP 解析及路由。"""
    method = "POST" if body else "GET"
    fields = {"Host": "127.0.0.1:8765", "Content-Length": len(body), **(headers or {})}
    lines = [f"{method} {path} HTTP/1.0", *(f"{k}: {v}" for k, v in fields.items()), "", ""]
    handler = dashboard.Handler.__new__(dashboard.Handler)
    handler.rfile = io.BytesIO("\r\n".join(lines).encode("ascii") + body)
    handler.wfile = io.BytesIO()
    handler.handle_one_request()
    return int(handler.wfile.getvalue().split(b" ", 2)[1])


class TestProjectDataIsolation(unittest.TestCase):
    def test_dashboard_console_is_outside_project_data(self):
        self.assertEqual(dashboard._data_dir(), Path(os.environ["CMCC_DASHBOARD_DATA"]))
        self.assertFalse(dashboard._data_dir().is_relative_to(ROOT))

    def test_dashboard_stats_and_runs_follow_legacy_code_dir_without_override(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(dashboard, "BASE", Path(tmp)), \
                mock.patch.object(paths, "code_dir", return_value=Path(tmp)), \
                mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": "", "CMCC_DATA_DIR": ""}):
            data = Path(tmp) / "gui_data"
            data.mkdir()
            dashboard.update_stats("test", sign_days=1)
            dashboard.append_run("签到", 1, True)
            self.assertEqual(dashboard.load_stats(), common.load_json(data / "stats.json"))
            self.assertEqual(dashboard.load_stats()["test"]["sign_days"], 1)
            self.assertEqual(dashboard.load_runs(), common.load_json(data / "runs.json"))
            self.assertEqual(dashboard.load_runs()[0]["label"], "签到")

    def test_project_writes_are_blocked_before_touching_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.json"
            source.write_text("{}", encoding="utf-8")
            writes = (
                lambda: (ROOT / "gui_data" / "console.log").write_text("blocked"),
                lambda: (ROOT / "configs" / "fixture.json").write_bytes(b"{}"),
                lambda: (ROOT / "configs_fj" / "fixture.json").open("a"),
                lambda: (ROOT / ".cmcc_ticket_cache_fixture.json").open("w"),
                lambda: os.replace(source, ROOT / "configs_fj" / "fixture.json"),
                lambda: common.atomic_write_json(ROOT / ".cmcc_jwt_cache_fixture.json", {}),
                lambda: common.update_json(ROOT / "gui_data" / "fixture.json", dict.clear),
            )
            for write in writes:
                with self.subTest(write=write), self.assertRaisesRegex(
                        PermissionError, "测试禁止写入项目数据"):
                    write()
            self.assertTrue(source.is_file())

    def test_today_done_uses_current_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(run_all, "BASE", base):
                run_all.mark_today_done()
            self.assertIn("date", common.load_json(base / "gui_data" / "today_done.json"))

    def test_audit_rmdir_with_dir_fd_does_not_block_temp_paths(self):
        """Linux 上 rmtree 传的是相对名 + dir_fd，不能按 cwd 误判成写项目数据。"""
        if not os.path.isdir("/proc/self/fd"):
            self.skipTest("需要 /proc/self/fd 才能按 dir_fd 解析路径")
        with tempfile.TemporaryDirectory() as tmp:
            fd = os.open(tmp, os.O_RDONLY)
            try:
                _guard._audit("os.rmdir", ("configs", fd))
                _guard._audit("os.rmdir", ("gui_data", fd))
            finally:
                os.close(fd)

    def test_audit_rmdir_without_dir_fd_still_blocks_project_data(self):
        """没有 dir_fd 的路径仍要拦住真实项目数据（只调钩子，不真删）。"""
        with self.assertRaisesRegex(PermissionError, "测试禁止写入项目数据"):
            _guard._audit("os.rmdir", (str(ROOT / "configs"), None))

    def test_temporary_directory_with_protected_subdirs_cleans_up(self):
        """临时目录里建 configs/gui_data 再清理，Linux 上不应被守卫拦下。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "configs").mkdir()
            (base / "gui_data").mkdir()
            snapshot = base
        # 退出 with 后清理：若把相对名按仓库根解析，这里会抛 PermissionError
        self.assertFalse(snapshot.exists())


# ======================================================================
# run_all 的参数分发与超时
# ======================================================================

@mock.patch.dict(__import__("os").environ, {"CMCC_ENABLE_WIP": "*"})
class TestRunAllRouting(unittest.TestCase):
    def _run(self, argv, policy=None):
        cmds = []

        def fake(cmd, **kw):
            cmds.append(cmd)
            return types.SimpleNamespace(returncode=0, stdout="ok", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            platforms = {k: dict(v) for k, v in run_all.PLATFORMS.items()}
            platforms["qwhd"]["dir"] = _fake_config_dir(tmp, "configs")
            platforms["bass"]["dir"] = _fake_config_dir(tmp, "configs_fj")
            # 漳州翻卡也读 configs/，不隔离就会拿到本机真实账号（地区已识别 → 多出命令）
            platforms["zhangzhou"]["dir"] = _fake_config_dir(tmp, "configs_zz")
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(run_all, "PLATFORMS", platforms))
                stack.enter_context(mock.patch.object(run_all.subprocess, "run", fake))
                stack.enter_context(mock.patch.object(sys, "argv", ["run_all.py", *argv]))
                stack.enter_context(mock.patch.object(run_all, "notify"))
                stack.enter_context(mock.patch.object(run_all, "mark_today_done"))
                stack.enter_context(redirect_stdout(io.StringIO()))
                if policy is not None:
                    # 传了策略就整份替换，用例结果不该取决于用户此刻勾了哪些开关
                    stack.enter_context(mock.patch.object(run_all, "load_policy",
                                                          lambda: policy))
                run_all.main()
        return cmds

    def test_sign_claims_rewards_by_default(self):
        """计划任务签到要带 --claim 领连签奖励；保活不带；策略关掉也不带。"""
        cmds = self._run([], policy={})
        qwhd = [c for c in cmds if any("cmcc_sign.py" in str(x) for x in c)]
        self.assertTrue(qwhd)
        self.assertTrue(all("--claim" in c for c in qwhd), qwhd)
        keep = [c for c in self._run(["--keepalive"], policy={})
                if any("cmcc_sign.py" in str(x) for x in c)]
        self.assertTrue(keep)
        self.assertFalse(any("--claim" in c for c in keep), keep)
        off = [c for c in self._run([], policy={"sign_claim": False})
               if any("cmcc_sign.py" in str(x) for x in c)]
        self.assertFalse(any("--claim" in c for c in off), off)

    def test_keepalive_passes_login_only(self):
        """保活必须只登录不签到：extra 曾只透传给 bass，qwhd 的 --login-only 被丢掉。"""
        cmds = self._run(["--keepalive"])
        self.assertTrue(cmds)
        for c in cmds:
            self.assertIn("cmcc_sign.py", c[1])
            self.assertIn("--login-only", c)
            self.assertNotIn("--dry-run", c)

    def test_daily_only_passes_flag_to_bass(self):
        cmds = self._run(["--daily-only"])
        self.assertTrue(cmds)
        bass = [c for c in cmds if "cmcc_fj.py" in c[1]]
        self.assertTrue(bass)          # 每日奖励那一轮必须真跑 BASS
        for c in bass:
            self.assertIn("--daily-only", c)
        # 转盘免费次数跟着这一轮一起抽
        self.assertTrue(any("cmcc_luck.py" in c[1] for c in cmds))

    def test_luck_also_does_add_count_tasks_by_default(self):
        """默认要把「加次数」任务做掉。

        旧实现写死 `--no-tasks`，每天白扔 2 次机会：4 个任务全回 0000、
        剩余次数 0 → 2（2026-11-22 实测）。
        """
        cmds = self._run(["--platform", "all", "--luck", "--dry-run"])
        # 三个顶层任务现在并发执行，启动顺序不固定
        self.assertEqual(sorted(Path(c[1]).name for c in cmds),
                         ["cmcc_fj.py", "cmcc_luck.py", "cmcc_sign.py"])
        bass = next(c for c in cmds if Path(c[1]).name == "cmcc_fj.py")
        luck = next(c for c in cmds if Path(c[1]).name == "cmcc_luck.py")
        conf = Path(bass[3])
        self.assertEqual(luck[2:], ["--key", conf.stem, "--dry-run"])
        self.assertNotIn("--no-tasks", luck)

    def test_luck_can_turn_off_add_count_tasks(self):
        """「设置」里取消勾选后必须真的不刷，否则开关是假的。"""
        cmds = self._run(["--platform", "all", "--luck", "--dry-run"],
                         policy={"bass": {}, "luck": True, "luck_tasks": False})
        luck = next(c for c in cmds if Path(c[1]).name == "cmcc_luck.py")
        self.assertIn("--no-tasks", luck)

    def test_top_level_switches_are_not_read_from_bass_section(self):
        """luck / xunbao 是顶层开关，早先从 policy["bass"] 里取，永远走默认 True。"""
        cmds = self._run(["--daily-only"],
                         policy={"bass": {}, "luck": False, "xunbao": False,
                                 "coupon_world": False, "xunbao_tasks": False})
        names = [Path(c[1]).name for c in cmds]
        self.assertNotIn("cmcc_luck.py", names)
        self.assertNotIn("cmcc_xunbao.py", names)
        bass = [c for c in cmds if "cmcc_fj.py" in c[1]][0]
        self.assertNotIn("--coupon-world", bass)

    def test_extra_only_goes_to_bass(self):
        """--extra 是给 BASS 的，不能塞给 qwhd（argparse 会直接报错）。

        注意必须写成 --extra=--roll：值以 -- 开头时 argparse 不接受空格分隔形式。
        """
        cmds = self._run(["--extra=--roll"])
        qwhd = [c for c in cmds if "cmcc_sign.py" in c[1]]
        bass = [c for c in cmds if "cmcc_fj.py" in c[1]]
        self.assertTrue(qwhd and bass)
        self.assertTrue(all("--roll" in c for c in bass))
        self.assertTrue(all("--roll" not in c for c in qwhd))

    def test_seckill_timeout_covers_the_wait(self):
        """10:30 启动等到 12:00 约 90 分钟，超时上限必须覆盖，否则开抢前就被 kill。"""
        fixed = datetime(2026, 11, 20, 10, 30, 0)
        fake_dt = types.SimpleNamespace(now=lambda: fixed)
        with mock.patch.object(run_all.datetime, "datetime", fake_dt):
            self.assertGreater(run_all.seckill_timeout("11:59:50"), 5000)
        self.assertEqual(run_all.seckill_timeout(""), 6 * 3600)
        self.assertGreaterEqual(run_all.seckill_timeout("00:00:00"), 900)

    def test_run_script_reports_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "a.json"
            conf.write_text("{}", encoding="utf-8")
            fake = lambda cmd, **kw: types.SimpleNamespace(
                returncode=1, stdout="", stderr="[ERROR] token 过期")
            with mock.patch.object(run_all.subprocess, "run", fake):
                name, ok, sec, text = run_all.run_script(ROOT / "cmcc_sign.py", conf, [], 10)
            self.assertFalse(ok)
            self.assertIn("token 过期", text)

    def test_run_script_keeps_national_process_logs_and_special_lines(self):
        award = "追剧领福利 抽奖成功"
        weekly = "本周已领，达到每周限领一次"
        log = "13:00 [INFO] 拓展活动开始"
        reply = types.SimpleNamespace(
            returncode=0, stdout=f"{award}\n{'x' * 1600}\n@@RESULT {{}}",
            stderr=f"{log}\n{log}\n{weekly}\n{award}",
        )
        with mock.patch.object(run_all.subprocess, "run", return_value=reply):
            _, ok, _, output = run_all.run_script(ROOT / "cmcc_sign.py", Path("test.json"), [], 10)
        self.assertTrue(ok)
        for line in (award, weekly, log, "@@RESULT {}"):
            self.assertEqual(output.count(line), 1)

    def test_run_script_keeps_result_line_longer_than_tail(self):
        """@@RESULT 行比 1500 字符的 tail 还长时，被截断会让 parse_result 什么都拿不到。"""
        payload = {"plat": "qwhd", "token": "ok", "sign_days": 27,
                   "pad": "x" * 1600}
        result = common.RESULT_MARK + json.dumps(payload, ensure_ascii=False)
        reply = types.SimpleNamespace(returncode=0, stdout="普通日志\n" + result + "\n", stderr="")
        with mock.patch.object(run_all.subprocess, "run", return_value=reply):
            _, ok, _, output = run_all.run_script(ROOT / "cmcc_sign.py", Path("test.json"), [], 10)
        self.assertTrue(ok)
        self.assertEqual(common.parse_result(output), payload)

    def test_run_script_keeps_result_line_before_tail(self):
        """@@RESULT 之后还有一大段日志时，结果行落在 tail 之外也不能丢。"""
        payload = {"plat": "bass", "token": "ok", "fodder": 750}
        result = common.RESULT_MARK + json.dumps(payload, ensure_ascii=False)
        noise = "尾部噪音\n" * 400
        reply = types.SimpleNamespace(returncode=0,
                                     stdout="普通日志\n" + result + "\n" + noise, stderr="")
        with mock.patch.object(run_all.subprocess, "run", return_value=reply):
            _, ok, _, output = run_all.run_script(ROOT / "cmcc_fj.py", Path("test.json"), [], 10)
        self.assertTrue(ok)
        self.assertEqual(common.parse_result(output), payload)

    def test_run_script_reports_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "a.json"
            conf.write_text("{}", encoding="utf-8")

            def fake(cmd, **kw):
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 1))

            with mock.patch.object(run_all.subprocess, "run", fake):
                name, ok, sec, text = run_all.run_script(ROOT / "cmcc_sign.py", conf, [], 1)
            self.assertFalse(ok)
            self.assertIn("超时", text)


class TestBatchRunPersistsSignState(unittest.TestCase):
    """批量跑（晨间计划任务 / 一键签到）也要把签到状态写进 stats.json。

    2026-11-30 的真实故障：11:40 的晨间任务和 12:32 的一键签到都签到成功了，
    但两条路都走 run_all 子进程，而 stats 只有「单号按钮」才会写，于是总览
    一直停在上一次单号操作（11-29 15:39）的日期上，卡片显示「今日未签」。
    """

    def _texts(self, tmp):
        dq = _fake_config_dir(tmp, "configs")
        db = Path(tmp) / "configs_fj"
        db.mkdir(parents=True, exist_ok=True)
        (db / "fj1.json").write_text(json.dumps({"phone": "13800001234",
                                                 "bearer_token": "tok"}), encoding="utf-8")
        return {
            dq / "1234.json": '@@RESULT {"plat": "qwhd", "token": "ok", "sign_days": 27,'
                              ' "today_signed": true, "flow_mb": 0.0, "tasks": 0, "dry_run": false}',
            db / "fj1.json": '@@RESULT {"plat": "bass", "key": "fj1", "token": "ok",'
                             ' "fodder": 650, "stage": "四阶 3000/25000", "today_signed": true,'
                             ' "flow_mb": 0.0, "tasks": 0, "feeds": 0, "dry_run": false}',
        }

    def test_run_platform_persists_today_signed(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "gui_data"
            data.mkdir()
            texts = self._texts(tmp)

            def fake_run_one(platform_key, conf, dry_run, extra, idx=1, total=1):
                return (conf.stem, True, 1.0, texts[conf])

            with mock.patch.object(run_all, "run_one", fake_run_one), \
                 mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": str(data)}), \
                 redirect_stdout(io.StringIO()):
                run_all.run_platform("qwhd", [Path(tmp) / "configs" / "1234.json"], False, [])
                run_all.run_platform("bass", [Path(tmp) / "configs_fj" / "fj1.json"], False, [])

            st = json.loads((data / "stats.json").read_text(encoding="utf-8"))
            self.assertEqual(st["qwhdhub:1234"]["today_signed_qwhd"], dashboard.TODAY())
            self.assertEqual(st["qwhdhub:1234"]["sign_days"], 27)
            self.assertEqual(st["BASS:fj1"]["today_signed_bass"], dashboard.TODAY())
            self.assertEqual(st["BASS:fj1"]["fodder"], 650)

    def test_non_sign_platform_results_are_ignored(self):
        """doumi 等其它脚本的 @@RESULT 不该被当成签到结果写进来。"""
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "gui_data"
            data.mkdir()
            dq = _fake_config_dir(tmp, "configs")
            conf = dq / "1234.json"
            text = '@@RESULT {"plat": "doumi", "token": "ok", "growth": 290, "signed": true}'

            def fake_run_one(platform_key, conf, dry_run, extra, idx=1, total=1):
                return (conf.stem, True, 1.0, text)

            with mock.patch.object(run_all, "run_one", fake_run_one), \
                 mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": str(data)}), \
                 redirect_stdout(io.StringIO()):
                run_all.run_platform("doumi", [conf], False, [])

            self.assertFalse((data / "stats.json").exists())

    def test_sign_stats_writes_without_importing_dashboard_or_touching_console_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "console"
            data.mkdir()
            console = data / "console.log"
            previous_log = b'{"t":"past","line":"keep me"}\n'
            console.write_bytes(previous_log)
            env = dict(os.environ, CMCC_DATA_DIR=tmp, CMCC_DASHBOARD_DATA=str(data))
            code = """
import os
import sys
from pathlib import Path

import run_all

before = dict(os.environ)
run_all._apply_sign_stats(
    Path("sample.json"),
    '@@RESULT {"plat":"qwhd","today_signed":true,"sign_days":2}',
)
assert "dashboard" not in sys.modules
assert "task_runner" not in sys.modules
assert os.environ == before
"""
            subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                           check=True, timeout=30, capture_output=True)
            self.assertEqual(console.read_bytes(), previous_log)
            st = json.loads((data / "stats.json").read_text(encoding="utf-8"))
            self.assertEqual(st["qwhdhub:sample"]["sign_days"], 2)


# ======================================================================
# 消消乐退出码
# ======================================================================

@unittest.skipUnless(HAS_CRYPTO, "需要 pycryptodome")
class TestXxlExitCode(unittest.TestCase):
    def _run(self, limit, ends, times=2, auto_times=False, stamina=4):
        calls = {"n": 0}
        state = {"level": 10}

        def fake_post(s, path, body=None, retries=1):
            if path == "getDailyPlayLimit":
                return limit
            if path == "playEnd":
                r = ends[min(calls["n"], len(ends) - 1)]
                calls["n"] += 1
                if str((r or {}).get("code")) == "0000":
                    state["level"] += 1
                return r
            return {"code": "0000", "data": []}

        def fake_get_json(s, path, params=None):
            if path == "indexInfo":
                return {"code": "0000", "data": {"gameLevel": state["level"],
                                                "physicalPower": stamina, "gold": 0}}
            return {"code": "0000", "data": {}}

        fake_time = types.SimpleNamespace(sleep=lambda *_: None,
                                          strftime=time.strftime, time=time.time)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = base / "fj.json"
            cfg.write_text(json.dumps({"bearer_token": "x" * 36}), encoding="utf-8")
            argv = ["cmcc_xiaoxiaole.py", "--config", str(cfg),
                    "--times", str(times), "--gap", "0"]
            if auto_times:
                argv.append("--auto-times")
            # record_award 必须挡住：这条用例会造一个「500MB月包券」，
            # 不拦的话每跑一次测试就往真实台账（gui_data/awards.json）里
            # 塞一条假到账，今天「已得流量」会凭空虚高 500MB。
            self.awards = []
            with mock.patch.object(XXL, "BASE", base), \
                 mock.patch.object(XXL, "post", fake_post), \
                 mock.patch.object(XXL, "get_json", fake_get_json), \
                 mock.patch.object(XXL, "make_session", lambda token: object()), \
                 mock.patch.object(XXL, "time", fake_time), \
                 mock.patch.object(XXL, "record_award",
                                   lambda *a, **k: self.awards.append(a)), \
                 mock.patch.object(sys, "argv", argv), \
                 redirect_stdout(io.StringIO()) as out:
                self.output = out
                rc = XXL.main()
            sp = base / "gui_data" / "xxl_state.json"
            self.xxl_state = json.loads(sp.read_text(encoding="utf-8")) if sp.is_file() else {}
            return rc

    def test_success_is_zero(self):
        limit = {"code": "0000", "data": {"playToken": "t", "reachedLimit": False}}
        ends = [{"code": "0000", "data": {"prizeName": "500MB月包券"}}]
        self.assertEqual(self._run(limit, ends), 0)
        self.assertIn("@@XXL_PLAYED 2", self.output.getvalue())

    def test_win_is_recorded_to_ledger(self):
        """中奖要进到账台账，否则「今天到手多少」少算消消乐那一份。"""
        limit = {"code": "0000", "data": {"playToken": "t", "reachedLimit": False}}
        ends = [{"code": "0000", "data": {"prizeName": "500MB月包券"}}]
        self._run(limit, ends)
        self.assertTrue(self.awards)
        self.assertEqual(self.awards[0][2], "500MB月包券")

    def test_daily_limit_reached_is_zero(self):
        """次数用尽是预期内收尾，不该天天触发失败推送。"""
        limit = {"code": "0000", "data": {"reachedLimit": True}}
        self.assertEqual(self._run(limit, [{"code": "0000"}]), 0)

    def test_stamina_exhausted_is_zero(self):
        limit = {"code": "0000", "data": {"playToken": "t"}}
        ends = [{"code": "-100", "msg": "您的体力不足，无法进行挑战"}]
        self.assertEqual(self._run(limit, ends), 0)
        self.assertIn("本次实际提交 0 局", self.output.getvalue())
        self.assertIn("@@XXL_PLAYED 0", self.output.getvalue())

    def test_single_rejected_round_is_failure(self):
        limit = {"code": "0000", "data": {"playToken": "t"}}
        self.assertEqual(self._run(limit, [{"code": "-100", "msg": "网关繁忙"}], times=1), 1)

    def test_xxl_state_persisted(self):
        limit = {"code": "0000", "data": {"playToken": "t", "todayPlayCount": 1, "reachedLimit": False}}
        ends = [{"code": "0000", "data": {"prizeName": "500MB月包券"}}]
        self.assertEqual(self._run(limit, ends, times=2), 0)
        st = self.xxl_state.get("fj") or {}
        self.assertEqual(st.get("level"), 12)
        self.assertEqual(st.get("stamina"), 4)
        self.assertEqual(st.get("today_play"), 2)
        self.assertEqual(len(st.get("last_rounds") or []), 2)

    def test_coin_tasks_reports_completed_and_empty_lists(self):
        completed = {"id": 1, "taskName": "分享活动", "hasComplete": True}
        for tasks, message in (([], "金币任务列表为空"), ([completed], "已完成「分享活动」，跳过")):
            with self.subTest(tasks=tasks), redirect_stdout(io.StringIO()) as out, \
                    mock.patch.object(XXL, "get_json", return_value={
                        "code": "0000", "data": {"taskInfoList": tasks},
                    }), mock.patch.object(XXL, "post") as post:
                XXL.do_coin_tasks(None)
            self.assertIn(message, out.getvalue())
            post.assert_not_called()

    def test_token_expired_is_one(self):
        self.assertEqual(self._run({"code": "401"}, [{"code": "0000"}]), 1)

    def test_token_expired_with_auto_times_and_zero_stamina_is_one(self):
        """实测回归：401 死号在 --auto-times 下被空 indexInfo 的体力 0 提前
        判成「体力已用完」soft_stop，退出码 0，被 run_all 亮成 ✓。"""
        rc = self._run({"code": "401", "msg": "未登陆"}, [{"code": "0000"}],
                       auto_times=True, stamina=0)
        self.assertEqual(rc, 1)
        self.assertIn("token 失效（401）", self.output.getvalue())

    def test_gateway_block_is_one(self):
        limit = {"code": "0000", "data": {"playToken": "t"}}
        ends = [{"code": "-100", "msg": "当前查询人数过多，请稍后再试"}]
        self.assertEqual(self._run(limit, ends, times=2), 1)

    def test_missing_play_token_is_one(self):
        limit = {"code": "0000", "data": {"playToken": ""}}
        self.assertEqual(self._run(limit, [{"code": "0000"}]), 1)

    def test_exit_code_propagates_to_process(self):
        """main() 的返回值必须经 sys.exit 传出去，否则 run_all 永远看到 0。"""
        p = subprocess.run([sys.executable, str(ROOT / "cmcc_xiaoxiaole.py"),
                            "--config", str(ROOT / "no_such_config.json")],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120)
        self.assertEqual(p.returncode, 1)


# ======================================================================
# 会话寿命
# ======================================================================

class TestSessionExpiry(unittest.TestCase):
    def test_heartbeat_does_not_extend_expiry(self):
        """同一个 cookie 心跳回写不能刷新 expires_at —— 服务端是 2 小时硬过期。"""
        import requests
        cfg = types.SimpleNamespace(phone="13800001234")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.json"
            s = requests.Session()
            s.cookies.set("QWHD_SESSION_TOKEN", "AAA", domain="wx.10086.cn", path="/")
            with mock.patch.object(cmcc_sign, "activity_session_file", lambda c: path):
                cmcc_sign.save_activity_session(s, "ref", cfg)
                first = json.loads(path.read_text(encoding="utf-8"))
                time.sleep(1.1)
                cmcc_sign.save_activity_session(s, "ref", cfg)      # 心跳
                again = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(again["at"], first["at"])
                self.assertEqual(again["expires_at"], first["expires_at"])
                # 换了新 cookie（重新登录）才重新起算
                s.cookies.set("QWHD_SESSION_TOKEN", "BBB", domain="wx.10086.cn", path="/")
                cmcc_sign.save_activity_session(s, "ref", cfg)
                fresh = json.loads(path.read_text(encoding="utf-8"))
                self.assertNotEqual(fresh["at"], first["at"])

    def test_dashboard_computes_left_min(self):
        """datetime.datetime 笔误会让剩余分钟永远是 null（异常被吞掉）。"""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            now = datetime.now()
            (d / "seckill_session_1234.json").write_text(json.dumps({
                "cookie": {"QWHD_SESSION_TOKEN": "x"}, "referer": "r",
                "at": now.isoformat(timespec="seconds"),
                "expires_at": (now + timedelta(minutes=90)).isoformat(timespec="seconds"),
            }), encoding="utf-8")
            with mock.patch.object(dashboard, "_data_dir", return_value=d):
                out = dashboard._list_seckill_sessions()
            self.assertEqual(len(out), 1)
            self.assertIsNotNone(out[0]["left_min"])
            self.assertTrue(88 <= out[0]["left_min"] <= 90)


# ======================================================================
# 计划任务触发器
# ======================================================================

class TestSchedTrigger(unittest.TestCase):
    """重复型任务必须「长期有效」，不能是一次性窗口。

    11-22 踩到的静默失效：MobileDailyReward 用 -Once + 17 小时重复，
    窗口一过就永久停摆，当天一次都没跑、也不报错；票据探针（2 分钟 × 1 天）
    同样停在 11-21 23:58。这里把它钉死。
    """

    def _ps(self, kind, t="00:00"):
        return dashboard._sched_ps(kind, t, r"C:\py\pythonw.exe",
                                   r"D:\proj\run_hidden.py")

    def test_repeat_tasks_use_long_duration(self):
        for kind in ("daily", "mail"):
            name, ps = self._ps(kind)
            self.assertIn("-Days 3650", ps, f"{kind} 的重复窗口不该再是短窗口")
            self.assertNotIn("-Hours 17", ps, f"{kind} 还是当年的 17 小时窗口")
            self.assertNotIn("-Days 1)", ps, f"{kind} 还是当年的 1 天窗口")

    def test_daily_task_is_hourly(self):
        _, ps = self._ps("daily")
        self.assertIn("-RepetitionInterval (New-TimeSpan -Hours 1)", ps)

    def test_mail_task_is_every_10_minutes(self):
        name, ps = self._ps("mail")
        self.assertEqual(name, "MobileMailWatch")
        self.assertIn("-RepetitionInterval (New-TimeSpan -Minutes 10)", ps)

    def test_trigger_kinds_are_known(self):
        """拼错类型会静默落到「每 2 分钟」兜底，把每小时任务跑成 720 次。"""
        known = {"daily", "hourly", "90m", "15m", "10m", "2m"}
        for kind, (name, bat, trig, note) in dashboard.SCHED_DEF.items():
            self.assertIn(trig, known, f"{kind} 的触发类型 {trig} 不认识")

    def test_repeat_start_never_in_past(self):
        """StartBoundary 落在过去会被推到明天，今天剩下的轮次全丢。"""
        now = datetime.now()
        s = dashboard._sched_start("00:00")
        h, m = (int(x) for x in s.split(":"))
        cand = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if now.hour == 0 and now.minute <= 2:
            self.skipTest("正好在零点附近，00:00 尚未过期")
        self.assertGreater(cand, now, f"起点 {s} 仍在过去")

    def test_daily_trigger_stays_fixed_time(self):
        """每天定时的那几个任务不能被改成「从现在开始」。"""
        _, ps = self._ps("morning", "11:40")
        self.assertIn("-Daily -At '11:40'", ps)
        self.assertNotIn("RepetitionInterval", ps)


# ======================================================================
# HAR 导入
# ======================================================================

class TestHarImport(unittest.TestCase):
    def _har(self, token, ts):
        return json.dumps({"log": {"entries": [{
            "startedDateTime": ts,
            "request": {"url": "https://wx.10086.cn/qwhdsso/appTokenLogin.do",
                        "headers": [],
                        "postData": {"text": json.dumps({
                            "token": token,
                            "userCheckId": format(13800001234, "X")})}}}]}})

    def test_newest_har_wins(self):
        """目录里放两份 HAR 时，必须让最新那份最后落地（曾按倒序处理，旧的覆盖新的）。"""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            old, new = d / "old.har", d / "new.har"
            old.write_text(self._har("JSESSIONID=OLD; UID=1; ticketID=x",
                                     "2026-11-20T01:00:00Z"), encoding="utf-8")
            new.write_text(self._har("JSESSIONID=NEW; UID=1; ticketID=x",
                                     "2026-11-20T02:00:00Z"), encoding="utf-8")
            os.utime(old, (1000000, 1000000))
            os.utime(new, (2000000, 2000000))
            with mock.patch.object(har_import, "BASE", d), \
                 mock.patch.object(har_import, "_verify_national"):
                lines, used = har_import.scan_dir(d)
            self.assertEqual(used, 2)
            cfg = json.loads((d / "configs" / "1234.json").read_text(encoding="utf-8"))
            self.assertTrue(cfg["app_token"].startswith("JSESSIONID=NEW"), cfg["app_token"])




# ======================================================================
# 跨进程状态写入
# ======================================================================

@contextmanager
def safe_temp_dir():
    """带重试清理的临时目录。

    Windows 上子进程刚退出时，它打开过的文件句柄可能还没释放，
    `TemporaryDirectory` 立刻 rmtree 会撞 `WinError 32 (PermissionError)`，
    表现为「同一份代码跑十次偶尔挂一次」的 flaky 测试。
    删不掉就重试几秒；仍旧不行就交给系统临时目录自己清，不判测试失败。
    """
    path = Path(tempfile.mkdtemp(prefix="cmcc_test_"))
    try:
        yield path
    finally:
        for _ in range(80):
            try:
                shutil.rmtree(path)
                return
            except OSError:
                time.sleep(0.05)


class TestVerifiedHarImport(unittest.TestCase):
    _har = TestHarImport._har
    def test_expired_national_leaves_working_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "configs" / "1234.json"
            target.parent.mkdir()
            old = {"phone": "13800001234", "app_token": "original"}
            target.write_text(json.dumps(old), encoding="utf-8")
            with mock.patch.object(har_import, "BASE", base), \
                 mock.patch.object(har_import, "_verify_national", side_effect=RuntimeError("已过期")):
                lines = har_import.apply(self._har("JSESSIONID=OLD; UID=1; ticketID=x", ""))
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), old)
            self.assertEqual(har_import.report_outcome(lines), (False, True))

    def test_bass_skips_newer_unusable_candidate(self):
        usable = "12345678-1234-1234-1234-123456789abc"
        rejected = "62345678-1234-1234-1234-123456789abc"
        har = {"log": {"entries": [
            {"startedDateTime": f"2026-11-22T04:00:0{i}Z",
             "request": {"url": "https://wap.fj.10086.cn/bass-cultivateGameServer/sign/getSignInfo",
                         "headers": [{"name": "Authorization", "value": f"Bearer {token}"}]}}
            for i, token in enumerate((usable, rejected))
        ]}}
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "configs_fj" / "fj2.json"
            target.parent.mkdir()
            target.write_text(json.dumps({"phone": "13800001234", "note": "保持"}), encoding="utf-8")
            with mock.patch.object(har_import, "BASE", base), \
                 mock.patch.object(har_import, "_masked_phone_of_bearer",
                                   side_effect=lambda token: "138****1234" if token == usable else ""), \
                 mock.patch.object(har_import, "_verify_bass"):
                lines = har_import.apply(json.dumps(har))
            cfg = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual((cfg["bearer_token"], cfg["note"]), (usable, "保持"))
            self.assertEqual(har_import.report_outcome(lines), (True, False))

    def test_bass_verification_uses_index_not_sign(self):
        """有效票在 sign_info 回 1600（前置任务未完成）时不能被误判为失效。"""
        import cmcc_fj as FJ
        cfg = {"bearer_token": "12345678-1234-1234-1234-123456789abc"}
        with mock.patch.object(FJ, "new_session"):
            with mock.patch.object(FJ, "call", side_effect=lambda s, c, key, **kw: (
                    {"ok": True, "code": "0000"} if key == "index_info"
                    else {"ok": False, "code": "1600", "msg": "前置任务未完成"})) as call:
                har_import._verify_bass(cfg)
        self.assertEqual([c.args[2] for c in call.call_args_list], ["index_info"])

    def test_bass_new_account_from_national_config(self):
        """只有全国 configs/ 有完整号时也要能认出账号，自动新建 configs_fj 配置。"""
        token = "12345678-1234-1234-1234-123456789abc"
        har = {"log": {"entries": [
            {"startedDateTime": "2026-11-23T07:12:42Z",
             "request": {"url": "https://wap.fj.10086.cn/bass-cultivateGameServer/index/getIndexInfo",
                         "headers": [{"name": "Authorization", "value": "Bearer " + token}]}}
        ]}}
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "configs").mkdir()
            (base / "configs" / "5678.json").write_text(
                json.dumps({"phone": "13900005678", "app_token": "x"}), encoding="utf-8")
            with mock.patch.object(har_import, "BASE", base), \
                 mock.patch.object(har_import, "_masked_phone_of_bearer", return_value="139****5678"), \
                 mock.patch.object(har_import, "_verify_bass"), \
                 mock.patch.object(har_import, "_mark_verified"):
                lines = har_import.apply(json.dumps(har))
            cfg = json.loads((base / "configs_fj" / "5678.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["bearer_token"], token)
            self.assertEqual(cfg["phone"], "13900005678")
            self.assertEqual(cfg["app_id"], "0")
            self.assertIn("已新建", "\n".join(lines))

    def test_partial_failure_notification_omits_success_details(self):
        with mock.patch.object(har_import, "notify", return_value=True) as send:
            har_import.notify_import_problem(["✓ 全国 1234：已更新配置", "✗ BASS：无法核实账号"])
        send.assert_called_once_with("HAR 部分导入失败", "✗ BASS：无法核实账号")


class TestHarSourceFileDeletion(unittest.TestCase):
    """导入成功后删除源 HAR；没写进凭证或删除失败都不能改变导入结论。"""

    _har = TestHarImport._har

    def test_success_deletes_source_file(self):
        """扫描导入：写进凭证的那份 HAR 应被删除，报告要写明。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "configs").mkdir()
            src = base / "capture.har"
            src.write_text(self._har("JSESSIONID=NEW; UID=1; ticketID=x",
                                     "2026-11-20T04:00:00Z"), encoding="utf-8")
            with mock.patch.object(har_import, "BASE", base), \
                 mock.patch.object(har_import, "_verify_national"):
                lines, used = har_import.scan_files([src])
            self.assertFalse(src.exists(), "成功导入后源 HAR 应被删除")
            self.assertTrue(any("已删除抓包文件 capture.har" in line for line in lines), lines)
            self.assertEqual(used, 1)

    def test_no_token_deletes_source_file(self):
        """一个凭证都没有的 HAR 留着没用还带隐私，直接删。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "no_token.har"
            src.write_text(json.dumps({"log": {"entries": []}}), encoding="utf-8")
            with mock.patch.object(har_import, "BASE", base):
                lines = har_import.apply(src.read_text(encoding="utf-8"), source_path=src)
            self.assertFalse(src.exists(), "没有任何凭证的 HAR 应被删除")
            self.assertNotIn(har_import.KEPT_HINT, lines)
            self.assertEqual(har_import.report_outcome(lines), (False, False))

    def test_scan_without_target_requests_deletes_file(self):
        """扫描时不含目标请求的 HAR 也直接删。"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "other.har"
            src.write_text(json.dumps({"log": {"entries": []}}), encoding="utf-8")
            lines, used = har_import.scan_files([src])
            self.assertFalse(src.exists())
            self.assertEqual(used, 0)
            self.assertTrue(any("已删除抓包文件 other.har" in line for line in lines), lines)

    def test_found_but_not_written_keeps_source_file(self):
        """抓到了凭证但实测登录/写配置失败：保留文件以便重试。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "configs").mkdir()
            src = base / "bad.har"
            text = self._har("JSESSIONID=NEW; UID=1; ticketID=x", "2026-11-20T04:00:00Z")
            src.write_text(text, encoding="utf-8")
            with mock.patch.object(har_import, "BASE", base),                  mock.patch.object(har_import, "_verify_national",
                                   side_effect=RuntimeError("登录失败")):
                lines = har_import.apply(text, source_path=src)
            self.assertTrue(src.exists(), "凭证没写进去时源文件必须保留")
            self.assertIn(har_import.KEPT_HINT, lines)

    def test_readonly_source_file_is_deleted(self):
        """微信接收的 HAR 是只读的：也要能删掉，不能报「删除失败」。"""
        import stat as _stat
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "configs").mkdir()
            src = base / "readonly.har"
            src.write_text(self._har("JSESSIONID=NEW; UID=1; ticketID=x",
                                     "2026-11-20T04:00:00Z"), encoding="utf-8")
            os.chmod(src, _stat.S_IREAD)
            try:
                with mock.patch.object(har_import, "BASE", base),                      mock.patch.object(har_import, "_verify_national"):
                    lines = har_import.apply(src.read_text(encoding="utf-8"), source_path=src)
            finally:
                if src.exists():
                    os.chmod(src, _stat.S_IWRITE | _stat.S_IREAD)
            self.assertFalse(src.exists(), lines)
            self.assertTrue(any("已删除抓包文件 readonly.har" in line for line in lines), lines)

    def test_delete_oserror_does_not_fail_import(self):
        """删除抛 OSError（被占用）时导入仍成功，只在报告里提示。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "configs").mkdir()
            src = base / "locked.har"
            text = self._har("JSESSIONID=NEW; UID=1; ticketID=x", "2026-11-20T04:00:00Z")
            src.write_text(text, encoding="utf-8")
            real_unlink = Path.unlink

            def fake_unlink(self, *a, **kw):
                if self == src:
                    raise OSError("文件被占用")
                return real_unlink(self, *a, **kw)

            with mock.patch.object(har_import, "BASE", base), \
                 mock.patch.object(har_import, "_verify_national"), \
                 mock.patch.object(Path, "unlink", fake_unlink):
                lines = har_import.apply(text, source_path=src)
            self.assertTrue(src.exists())
            self.assertEqual(har_import.report_outcome(lines), (True, False),
                             "删除失败不能把导入改成失败")
            self.assertTrue(any("删除失败" in line and "locked.har" in line for line in lines), lines)
            self.assertFalse(any(line.startswith("✗") for line in lines), lines)


class TestCrossProcessState(unittest.TestCase):
    def test_update_json_does_not_lose_updates(self):
        """4 个进程同时改同一份 json，各自的 key 都要留下（原子写防不了丢更新）。"""
        with safe_temp_dir() as tmp:
            p = Path(tmp) / "state.json"
            code = (
                "import sys,time;sys.path.insert(0,r'%s');import common;"
                "common.update_json(r'%s', lambda st: (time.sleep(0.2), st.update({sys.argv[1]:1})))"
            ) % (ROOT, p)
            procs = [subprocess.Popen([sys.executable, "-c", code, f"k{i}"],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                     for i in range(4)]
            for pr in procs:
                out, err = pr.communicate(timeout=120)
                self.assertEqual(pr.returncode, 0, err.decode("utf-8", "replace"))
            st = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(sorted(st), ["k0", "k1", "k2", "k3"])


# ======================================================================
# 控制台安全边界
# ======================================================================

class TestDashboardGuards(unittest.TestCase):
    def test_safe_conf_path_rejects_escape(self):
        for bad in ("../config.json", "configs/../../x.json", "C:/Windows/win.ini",
                    "/etc/passwd", "configs/.hidden.json", "configs/sub/a.json",
                    "configs_fj/..\\evil.json", "", None):
            self.assertIsNone(dashboard.safe_conf_path(bad), bad)
        ok = dashboard.safe_conf_path("configs/1234.json")
        self.assertIsNotNone(ok)
        self.assertEqual(ok.parent.name, "configs")

    def test_sched_reg_rejects_injected_time(self):
        """time 会插进单引号 PowerShell 串，不校验就能闭合引号执行任意命令。"""
        r = dashboard.do_action({"action": "sched_reg", "kind": "morning",
                                 "time": "08:30'; Start-Process calc; '"})
        self.assertFalse(r["ok"])

    def test_bass_token_new_rejects_traversal(self):
        r = dashboard.do_action({"action": "bass_token_new", "name": "..\\..\\evil"})
        self.assertFalse(r["ok"])

    def test_run_actions_reject_bad_config_path(self):
        for act in ("seckill_run", "xxl_run"):
            r = dashboard.do_action({"action": act, "file": "../config.json"})
            self.assertFalse(r["ok"], act)

    def test_account_delete_rejects_traversal(self):
        """删除账号必须复用 safe_conf_path，不能删项目外的文件。"""
        r = dashboard.do_action({"action": "account_delete", "file": "../config.json"})
        self.assertFalse(r["ok"])

    def test_account_delete_cleans_state(self):
        """删账号：配置文件、死号标记、stats、会话都清；历史台账保留。"""
        import json as _json
        import tempfile
        from pathlib import Path as _Path
        from unittest import mock as _mock
        with tempfile.TemporaryDirectory() as tmp:
            root = _Path(tmp)
            (root / "configs").mkdir()
            (root / "gui_data").mkdir()
            conf = root / "configs" / "9999.json"
            conf.write_text('{"phone": "13800001234"}', encoding="utf-8")
            d = root / "gui_data"
            (d / "dead_tokens.json").write_text(
                _json.dumps({"configs/9999.json": {"mtime": 1, "date": "2026-11-29"}}),
                encoding="utf-8")
            (d / "stats.json").write_text(_json.dumps({
                "9999": {"sign_days": 3}, "qwhdhub:9999": {"token": "ok"},
                "BASS:9999": {"fodder": 100}, "其他号": {"x": 1}}), encoding="utf-8")
            (d / "seckill_session_9999.json").write_text("{}", encoding="utf-8")
            (d / "awards.json").write_text('{"8888": []}', encoding="utf-8")
            (root / ".cmcc_jwt_cache_9999.json").write_text("{}", encoding="utf-8")
            (d / "mail_need.json").write_text(_json.dumps(
                {"needed": True, "accounts": ["...9999"]}), encoding="utf-8")
            (d / "luck_state.json").write_text(_json.dumps({"9999": {"x": 1}, "8888": {"x": 2}}), encoding="utf-8")
            (d / "daily_state.json").write_text(_json.dumps({"9999": {"x": 1}}), encoding="utf-8")
            with _mock.patch.object(dashboard, "BASE", root), \
                 _mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": str(d)}):
                r = dashboard.do_action({"action": "account_delete", "file": "configs/9999.json"})
            self.assertTrue(r["ok"], r)
            self.assertFalse(conf.exists())
            self.assertEqual(_json.loads((d / "dead_tokens.json").read_text(encoding="utf-8")), {})
            st = _json.loads((d / "stats.json").read_text(encoding="utf-8"))
            self.assertEqual(st, {"其他号": {"x": 1}})
            self.assertFalse((d / "seckill_session_9999.json").exists())
            self.assertTrue((d / "awards.json").exists())  # 历史台账保留
            self.assertFalse((root / ".cmcc_jwt_cache_9999.json").exists())
            need = _json.loads((d / "mail_need.json").read_text(encoding="utf-8"))
            self.assertEqual(need["accounts"], [])
            self.assertFalse(need["needed"])
            # 全国号只清 luck_state；福建专属的 daily_state 同尾号快照不能误清
            self.assertEqual(_json.loads((d / "luck_state.json").read_text(encoding="utf-8")), {"8888": {"x": 2}})
            self.assertIn("9999", _json.loads((d / "daily_state.json").read_text(encoding="utf-8")))

    def test_host_of(self):
        self.assertEqual(dashboard._host_of("127.0.0.1:8765"), "127.0.0.1")
        self.assertEqual(dashboard._host_of("http://localhost:8765"), "localhost")
        self.assertEqual(dashboard._host_of("https://evil.example"), "evil.example")
        self.assertEqual(dashboard._host_of("[::1]:8765"), "[::1]")

    def test_local_only(self):
        def h(headers):
            obj = dashboard.Handler.__new__(dashboard.Handler)
            obj.headers = headers
            return obj
        self.assertTrue(h({"Host": "127.0.0.1:8765"})._local_only())
        self.assertTrue(h({"Host": "localhost:8765",
                           "Origin": "http://localhost:8765"})._local_only())
        self.assertFalse(h({"Host": "evil.example:8765"})._local_only())
        self.assertFalse(h({"Host": "127.0.0.1:8765",
                            "Origin": "https://evil.example"})._local_only())

    def test_http_guards_end_to_end(self):
        self.assertEqual(_dashboard_status("/api/bass_cfg?file=configs/1234.json"), 404)
        self.assertEqual(_dashboard_status(
            "/api/action", body=b'{"action":"stop"}',
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"}), 403)
        self.assertEqual(_dashboard_status(
            "/api/action", body=b'{"action":"stop"}', headers={"Content-Type": "text/plain"}), 415)
        self.assertEqual(_dashboard_status("/"), 200)


# ======================================================================
# 结构化结果（取代正则解析日志）
# ======================================================================

class TestStructuredResults(unittest.TestCase):
    def test_emit_parse_roundtrip(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            common.emit_result({"plat": "qwhd", "sign_days": 12})
        self.assertEqual(common.parse_result(buf.getvalue()),
                         {"plat": "qwhd", "sign_days": 12})

    def test_parse_result_takes_last(self):
        self.assertEqual(common.parse_result('@@RESULT {"a":1}\n噪音\n@@RESULT {"a":2}\n'),
                         {"a": 2})
        self.assertIsNone(common.parse_result("没有结果行"))
        self.assertIsNone(common.parse_result("@@RESULT {坏 json"))

    def test_deeply_nested_json_keeps_existing_fallbacks(self):
        # CPython 的 JSON 解码器还有独立于 sys.getrecursionlimit() 的 C 层限制。
        depth = 10_000
        deep_json = "[" * depth + "]" * depth
        with self.assertRaises(RecursionError):
            json.loads(deep_json)
        self.assertIsNone(common.parse_result("@@RESULT " + deep_json))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runs.json"
            path.write_text(deep_json, encoding="utf-8")
            with mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": tmp}):
                self.assertEqual(dashboard.load_runs(), [])
                self.assertIsNone(dashboard.load_json(path))
                self.assertEqual(dashboard._cached_json(path, {"fallback": True}),
                                 {"fallback": True})
            buf = io.StringIO()
            with redirect_stdout(buf), self.assertRaises(SystemExit) as exc:
                common.load_config(path)
            self.assertEqual(exc.exception.code, 1)
            self.assertIn("配置文件解析失败", buf.getvalue())

    def test_qwhd_parser_prefers_json_over_log_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "stats.json"
            text = ("当前累计签到 999 天，今日已签\n"
                    '@@RESULT {"plat":"qwhd","token":"ok","sign_days":12,'
                    '"today_signed":true,"flow_mb":100,"last_reward":"100MB"}')
            with mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": str(sf.parent)}):
                dashboard.parse_qwhd_output("k", text)
            st = json.loads(sf.read_text(encoding="utf-8"))["k"]
            self.assertEqual(st["sign_days"], 12)        # 不是日志里的 999
            self.assertEqual(st["flow_mb_total"], 100.0)
            self.assertEqual(st["token_qwhd"], "ok")

    def test_bass_parser_prefers_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "stats.json"
            text = ('@@RESULT {"plat":"bass","token":"ok","fodder":750,'
                    '"stage":"第2阶 250/5000","fb_exchange":"1.5GB",'
                    '"today_signed":true,"flow_mb":500,"tasks":3,"feeds":2,'
                    '"last_reward":"500MB月包券"}')
            with mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": str(sf.parent)}):
                dashboard.parse_bass_output("k", text)
            st = json.loads(sf.read_text(encoding="utf-8"))["k"]
            self.assertEqual(st["fodder"], 750)
            self.assertEqual(st["fb_exchange"], "1.5GB")
            self.assertEqual(st["tasks_done_total"], 3)
            self.assertEqual(st["feeds_total"], 2)
            self.assertEqual(st["flow_mb_total"], 500.0)

    def test_bass_idle_does_not_claim_token_ok(self):
        """本地短路那轮根本没发请求，不能据此说 token 有效。"""
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "stats.json"
            text = '@@RESULT {"plat":"bass","token":"ok","idle":true,"today_signed":true}'
            with mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": str(sf.parent)}):
                dashboard.parse_bass_output("k", text)
            st = json.loads(sf.read_text(encoding="utf-8"))["k"]
            self.assertNotIn("token_bass", st)

    def test_legacy_fallback_still_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "stats.json"
            with mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": str(sf.parent)}):
                dashboard.parse_qwhd_output("k", "当前累计签到 7 天，今日已签\n活动会话建立成功")
            st = json.loads(sf.read_text(encoding="utf-8"))["k"]
            self.assertEqual(st["sign_days"], "7")
            self.assertEqual(st["token_qwhd"], "ok")

    def test_api_post_refreshes_timestamp_on_retry(self):
        """1006 按时间戳判定，带旧时间戳重试只会继续被拒。"""
        bodies = []

        class FakeSession:
            def post(self, url, json=None, timeout=None):
                bodies.append(dict(json))
                code = "1006" if len(bodies) == 1 else "0"
                return types.SimpleNamespace(
                    status_code=200, json=lambda: {"code": code, "msg": "", "data": {}})

        with mock.patch.object(common.time, "sleep", lambda *_: None):
            res = common.api_post(FakeSession(), "https://x",
                                  body={"appId": 0, "timestamp": 1}, retries=1)
        self.assertTrue(res["ok"])
        self.assertEqual(len(bodies), 2)
        self.assertNotEqual(bodies[0]["timestamp"], bodies[1]["timestamp"])


# ======================================================================
# 端到端：真实 main() → @@RESULT → 控制台解析 → 统计落库
# ======================================================================

class TestEndToEndResult(unittest.TestCase):
    def test_bass_main_emits_result_dashboard_can_use(self):
        import cmcc_fj
        data = {
            "index_info": {"fodderSurplus": 750, "feedCountToday": 3},
            "sign_info": {"todaySign": True, "openSignTime": True, "cycleToday": 5,
                          "signBeginHour": 6,
                          "signDateList": [{"today": True, "fodder": 1200},
                                           {"fodder": 1500}]},
            "daily_list": [{"taskName": "阶段一", "taskStatus": "RECEIVED",
                            "currentTask": False, "fodder": 150,
                            "limitInfo": {"intervalMinutes": 60}}],
            "lucky_bag": {"currentFeedCount": 100, "nextTriggerCount": 300,
                          "needMoreFeeds": 200, "isNearTrigger": False},
            "stage_info": {"stageInfo": {"stageName": "第2阶",
                                         "feedNeedFodderCount": 5000},
                           "feedFodders": 250},
            "fb_index": {"exchangeFlow": 1.5, "exchangeFlowUnit": "GB",
                         "exchangeFlowValue": 1536, "hasTaskToDo": False},
            "fb_tasks": [{"id": 12, "completeStatus": "0"}],
            "next_receive": {"taskName": "喂养累计", "taskStatus": "COMPLETED",
                             "fodder": 950, "recordId": 499520178,
                             "expireTime": "2999-01-01 00:00:00"},
            # 老号 fj1 无喂养轮次链，getMeetTask 回 1606「非新人」
            "meet_task": None,
        }

        def fake_call(s, cfg, key, retries=1, extra=None):
            if key == "meet_task":
                return {"ok": False, "code": "1606", "msg": "非新人", "data": None}
            return {"ok": True, "code": "0000", "msg": "", "data": data[key]}

        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            cfg = d / "fj1.json"
            cfg.write_text(json.dumps({"bearer_token": "x" * 36, "app_id": "0",
                                       "phone": "13800001234"}), encoding="utf-8")
            sf = d / "stats.json"
            with mock.patch.object(cmcc_fj, "call", fake_call), \
                 mock.patch.object(cmcc_fj, "call_post", side_effect=AssertionError("只读总览禁止上报")), \
                 mock.patch.object(cmcc_fj, "new_session", lambda c: object()), \
                 mock.patch.object(cmcc_fj, "pause", lambda *a, **k: None), \
                 mock.patch.object(cmcc_fj, "BASE", d), \
                 mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": str(sf.parent)}), \
                 mock.patch.object(sys, "argv", ["cmcc_fj.py", "--config", str(cfg), "--dry-run"]), \
                 redirect_stdout(buf):
                rc = cmcc_fj.main()
                self.assertEqual(rc, 0)
                text = buf.getvalue()
                self.assertIn("未完成任务=1 个", text)
                fb_state = json.loads((d / "gui_data" / "flowbank_state.json").read_text(encoding="utf-8"))
                self.assertEqual(fb_state["fj1"]["tasks"]["12"]["status"], "0")
                r = common.parse_result(text)
                self.assertIsNotNone(r, "main() 必须输出 @@RESULT 行")
                self.assertEqual(r["plat"], "bass")
                self.assertEqual(r["fodder"], 750)
                self.assertEqual(r["feed_reward"]["fodder"], 950,
                                 "可领未领的投喂累计奖励要进结构化结果")
                # 控制台拿同一份输出解析，统计要真的落库。
                # 必须在 mock 作用域内调用，否则会写到真实的 gui_data/stats.json
                dashboard.parse_bass_output("fj1", text)
                st = json.loads(sf.read_text(encoding="utf-8"))["fj1"]
            self.assertEqual(st["fodder"], 750)
            self.assertEqual(st["fb_exchange"], "1.5GB")
            self.assertEqual(st["today_signed_bass"], dashboard.TODAY())
            self.assertIn("第2阶", st["stage"])
            self.assertEqual(st["token_bass"], "ok")


# ======================================================================
# 前端拆分与打包
# ======================================================================

class TestFrontendSplit(unittest.TestCase):
    def test_html_file_matches_loaded_constant(self):
        f = ROOT / "static" / "index.html"
        self.assertTrue(f.is_file())
        self.assertEqual(dashboard.INDEX_HTML, f.read_text(encoding="utf-8"))
        bundle = dashboard.load_frontend_bundle()
        for marker in ("runSeckill", "seckill_run", "cmcc_seckill.py"):
            self.assertIn(marker, bundle)

    def test_missing_frontend_fails_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(dashboard, "BASE", Path(tmp)), \
                 mock.patch.object(sys, "frozen", False, create=True):
                with self.assertRaises(SystemExit):
                    dashboard._load_frontend()

    def test_frozen_frontend_resolves_from_meipass(self):
        """exe 运行时页面在 PyInstaller 解包目录里，不在 exe 同级目录。"""
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            (bundle / "static").mkdir(parents=True)
            (bundle / "static" / "index.html").write_text("<html>frozen</html>", encoding="utf-8")
            with mock.patch.object(dashboard, "BASE", Path(tmp) / "exe_dir"), \
                 mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "_MEIPASS", str(bundle), create=True):
                self.assertEqual(dashboard._load_frontend(), "<html>frozen</html>")

    def test_build_config_bundles_static(self):
        spec = (ROOT / "签到领福利.spec").read_text(encoding="utf-8")
        bat = (ROOT / "build_exe.bat").read_text(encoding="utf-8")
        self.assertIn("('static', 'static')", spec)
        # bat 必须从 spec 构建：用命令行参数会让 PyInstaller 重新生成 spec、覆盖手工配置
        self.assertIn("签到领福利.spec", bat)


# ======================================================================
# fixture 隐私（本仓库是公开的）
# ======================================================================

class TestFixturePrivacy(unittest.TestCase):
    """测试 fixture 只能用合成号码，别把真实手机号写进公开仓库。"""

    SYNTHETIC = {"13800001234", "13900005678", "13800138000", "13800008000"}

    def test_no_real_mobile_numbers_in_fixtures(self):
        for p in sorted((ROOT / "tests").glob("*.py")):
            for n in re.findall(r"\b1[3-9]\d{9}\b", p.read_text(encoding="utf-8")):
                # 失败信息里也要脱敏，别把号码打进 CI 日志
                self.assertIn(n, self.SYNTHETIC,
                              f"{p.name} 出现非合成手机号 {n[:3]}****{n[-4:]}，"
                              f"请换成 TestFixturePrivacy.SYNTHETIC 里的号码")


# ======================================================================
# Python 3.9 兼容（README 承诺的最低版本）
# ======================================================================

class TestPython39Compat(unittest.TestCase):
    def test_pep604_annotations_have_future_import(self):
        for p in sorted(ROOT.glob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            has_future = any(
                isinstance(n, ast.ImportFrom) and n.module == "__future__"
                and any(a.name == "annotations" for a in n.names)
                for n in tree.body)
            uses_union = False
            for n in ast.walk(tree):
                anns = []
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    a = n.args
                    anns = [x.annotation for x in
                            a.posonlyargs + a.args + a.kwonlyargs if x.annotation]
                    if n.returns:
                        anns.append(n.returns)
                elif isinstance(n, ast.AnnAssign) and n.annotation:
                    anns = [n.annotation]
                for ann in anns:
                    if any(isinstance(s, ast.BinOp) and isinstance(s.op, ast.BitOr)
                           for s in ast.walk(ann)):
                        uses_union = True
            if uses_union:
                self.assertTrue(
                    has_future,
                    f"{p.name} 用了 X|Y 注解但没有 from __future__ import annotations，"
                    f"Python 3.9 导入即 TypeError")

    def test_no_syntax_newer_than_39(self):
        for p in sorted(ROOT.glob("*.py")):
            ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 9))


class TestFrozenPathGuards(unittest.TestCase):
    """onefile exe 解包到临时目录，配置不能写到那里。

    真实故障：界面显示「HAR 导入完成」，但 configs/*.json 一个字节没变——
    因为冻结后模块的 __file__ 指向 _MEIxxxx 临时目录，写进去的配置随进程退出消失。
    """

    def test_app_base_uses_exe_dir_when_frozen(self):
        """冻结时 app_base() 必须指向 exe 所在目录，而不是 __file__ 的临时目录。"""
        import common
        import sys
        with tempfile.TemporaryDirectory() as d:
            fake_exe = Path(d) / "签到控制台.exe"
            fake_exe.write_text("x", encoding="utf-8")
            old_frozen = getattr(sys, "frozen", None)
            old_exe = sys.executable
            try:
                sys.frozen = True
                sys.executable = str(fake_exe)
                with mock.patch.object(sys, "platform", "win32"):
                    self.assertEqual(common.app_base().resolve(), Path(d).resolve())
            finally:
                if old_frozen is None:
                    del sys.frozen
                else:
                    sys.frozen = old_frozen
                sys.executable = old_exe

    def test_har_import_base_is_app_base(self):
        """har_import 会被 exe 动态导入，BASE 必须用 app_base()。"""
        import har_import
        import common
        self.assertEqual(har_import.BASE.resolve(), common.app_base().resolve())

    def test_no_module_writes_to_frozen_tempdir(self):
        """凡是会被 exe 动态导入的模块，都不能用 Path(__file__).parent 当数据目录。"""
        import ast
        # 这些模块跑在 exe 里（dashboard 动态 import 它们或 --run-script 直接运行）
        for name in ("har_import.py", "common.py",
                     "cmcc_fj.py", "cmcc_xiaoxiaole.py", "cmcc_luck.py",
                     "cmcc_xunbao.py", "run_all.py", "probe_fj.py", "mail_watch.py"):
            src = (ROOT / name).read_text(encoding="utf-8")
            tree = ast.parse(src)
            for node in tree.body:
                # 只看模块顶层的 BASE = ... 赋值
                if isinstance(node, ast.Assign):
                    targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                    if "BASE" in targets:
                        seg = ast.get_source_segment(src, node.value) or ""
                        self.assertNotIn(
                            "__file__",
                            seg,
                            f"{name} 的 BASE 不能用 __file__（冻结后指向临时目录），"
                            "应改用 common.app_base()")

    def test_write_json_verifies_readback(self):
        """写完必须复读校验，避免'报告成功但文件没落盘'。"""
        import har_import
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"
            har_import._write_json(p, {"a": 1})
            self.assertTrue(p.is_file())
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"a": 1})

    def test_max_body_allows_large_har(self):
        """抓包 HAR 常在 20~70MB，64MB 上限会把正常文件直接拒掉（413）。"""
        import dashboard
        self.assertGreaterEqual(
            dashboard.MAX_BODY, 128 * 1024 * 1024,
            "MAX_BODY 太小，大 HAR 上传会返回 413")

    def test_find_har_files_covers_wechat(self):
        """微信接收目录必须被纳入搜索范围（抓包文件常从微信直接拖过来）。"""
        src = (ROOT / "common.py").read_text(encoding="utf-8")
        self.assertIn("msg/file", src)
        self.assertIn("xwechat_files", src)

    def test_frontend_shows_import_error(self):
        """导入失败原因要留在页面上，不能只靠一闪而过的 toast。"""
        html = dashboard.load_frontend_bundle()
        self.assertIn("harOut", html)
        # afterHar 里必须有 err 分支
        i = html.find("function afterHar")
        j = html.find("function importHar")
        seg = html[i:j]
        self.assertIn("err", seg)
    def test_import_writes_into_project_dir_not_temp(self):
        """导入必须写进项目目录 —— 这正是「显示导入了但配置没变」的根因。

        真实故障复现步骤：
          1. exe 冻结，模块 __file__ 指向 _MEIxxxx 临时目录
          2. 导入写进临时目录
          3. exe 关闭，临时目录被清理，configs/*.json 从未变过
        这里直接断言：apply() 之后，项目目录下的 configs 真的变了。
        """
        import har_import
        with tempfile.TemporaryDirectory() as d:
            fake_cfg_dir = Path(d) / "configs"
            fake_cfg_dir.mkdir()
            target = fake_cfg_dir / "1234.json"  # 合成号 13800001234 的尾号
            target.write_text(json.dumps({
                "app_token": "old", "phone": "13800001234",
            }), encoding="utf-8")

            real_base = har_import.BASE
            try:
                har_import.BASE = Path(d)
                har = {"log": {"entries": [{
                    "startedDateTime": "2026-11-20T11:40:00.000000Z",
                    "request": {
                        "url": "https://wx.10086.cn/qwhdsso/appTokenLogin?sid=X",
                        "method": "POST",
                        "headers": [{"name": "Cookie", "value": "x"}],
                        "postData": {"text": json.dumps({
                            "token": "JSESSIONID=NEWTOKEN; UID=u; ticketID=ShanDong; Secure",
                            "provinceCode": "591", "cityCode": "0596",
                            "carrierOperator": "002", "appVersionCode": "12.5.7",
                            "userCheckId": "3368b4ed2"})},
                    }}]}}
                with mock.patch.object(har_import, "_verify_national"):
                    har_import.apply(json.dumps(har))
                after = json.loads(target.read_text(encoding="utf-8"))
                self.assertIn("NEWTOKEN", after["app_token"],
                              "导入没有写进 configs 目录 —— 又退回了临时目录的老问题")
            finally:
                har_import.BASE = real_base

    def test_verify_reports_login_failure(self):
        """导入后必须实测登录一次，假票不能报「导入成功」。"""
        import har_import
        import inspect
        src = inspect.getsource(har_import)
        self.assertIn("exchange_session", src)
        self.assertIn("实测登录", src)


class TestContinuousStage(unittest.TestCase):
    """2026-11-20 12:36 抓包发现的 continuousStage 升阶接口。"""

    def test_endpoint_registered(self):
        """continuousStage 端点必须注册，否则升阶分支拿不到 URL。"""
        import cmcc_fj
        self.assertIn("continuous_stage", cmcc_fj.EP)
        self.assertTrue(cmcc_fj.EP["continuous_stage"].endswith("/stage/continuousStage"))

    def test_flag_exists_and_is_exclusive(self):
        """--continue-stage 与 --auto-claim 互斥，两个都传必须报错退出。"""
        src = (ROOT / "cmcc_fj.py").read_text(encoding="utf-8")
        self.assertIn('--continue-stage', src)
        self.assertIn("参数冲突", src)

    def test_133_branch_has_continue_path(self):
        """code=133 时若指定 --continue-stage，要调用升阶而不是领奖。"""
        import inspect
        import cmcc_fj
        src = inspect.getsource(cmcc_fj)
        i = src.find('str(r.get("code")) == "133"')
        self.assertGreater(i, 0, "133 分支不能丢")
        seg = src[i:i+700]
        self.assertIn("continue_stage", seg, "133 分支里要有升阶路径")

    def test_docs_record_prize_table(self):
        """6 阶奖品表要归档，避免下次重新逆向。"""
        doc = (ROOT / "docs" / "bass.md").read_text(encoding="utf-8")
        self.assertIn("continuousStage", doc)
        self.assertIn("10GB月包", doc)
        self.assertIn("code=133", doc)


class FakeHttpResp:
    """模拟 requests.Response：只需要 json() 与 raise_for_status()。"""

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class TestWedPuzzle(unittest.TestCase):
    """周三充值日：签到打卡（拼图/抽奖辅助函数保留待 constId 确认后启用）。"""

    def test_is_signed_accepts_int_and_str(self):
        from cmcc_wed import is_signed
        self.assertTrue(is_signed({"isTodaySign": 1}))
        self.assertTrue(is_signed({"isTodaySign": "1"}))
        self.assertFalse(is_signed({"isTodaySign": 0}))
        self.assertFalse(is_signed({}))

    def test_sign_task_not_manual(self):
        import cmcc_wed as W
        lines = W.task_lines([{"taskId": W.SIGN_TASK_ID,
                               "title": "浏览签到活动页面", "status": 0}])
        self.assertTrue(any("可自动上报" in l for l in lines),
                        "签到打卡任务必须可自动化")

    def test_do_sign_retries_on_160030(self):
        import cmcc_wed as W
        calls = []

        class FS:
            def post(self, url, json=None, headers=None, timeout=None):
                calls.append(json)
                if len(calls) < 3:
                    return FakeHttpResp({"code": "160030", "msg": "网络异常，请稍后重试"})
                return FakeHttpResp({"code": "0", "msg": "success"})

        lines = []
        with mock.patch.object(W.time, "sleep"):
            W.do_sign(FS(), "ref", lines)
        self.assertEqual(len(calls), 3, "160030 应重试到成功")
        self.assertEqual(calls[0], {"taskId": "llym"})
        self.assertTrue(any("打卡成功" in l for l in lines))

    def test_puzzle_complete_needs_every_piece(self):
        from cmcc_wed import puzzle_complete
        self.assertFalse(puzzle_complete({"a": "1", "b": "0"}))
        self.assertTrue(puzzle_complete({"a": "1", "b": "2"}))
        self.assertFalse(puzzle_complete({}))

    def test_quota_left_uses_monthly_quota(self):
        from cmcc_wed import quota_left
        self.assertEqual(quota_left({"requireTimes": 4, "completedTimes": 2}), 2)
        self.assertEqual(quota_left({"requireTimes": 4, "completedTimes": 9}), 0)
        self.assertIsNone(quota_left({}))

    def test_task_lines_marks_manual_tasks(self):
        from cmcc_wed import task_lines
        tasks = [
            {"taskId": "czhf", "title": "充值满10元", "status": 0, "addDrawTimes": 1},
            {"taskId": "ll_x", "title": "浏览页面", "status": 0, "addDrawTimes": 1},
            {"taskId": "done1", "title": "已完成任务", "status": 2, "addDrawTimes": 1},
        ]
        lines = task_lines(tasks)
        self.assertTrue(any("充值满10元" in l and "·" in l for l in lines),
                        "真实充值任务必须标成不代做")
        self.assertTrue(any("浏览页面" in l and "→" in l for l in lines))
        self.assertTrue(any("已完成任务" in l and "✓" in l for l in lines))

    def test_finish_tasks_skips_manual_tasks(self):
        import cmcc_wed as W
        calls = []

        class FS:
            def post(self, url, json=None, headers=None, timeout=None):
                calls.append((url, json))
                return FakeHttpResp({"code": "0", "data": {"addDrawTimes": 1}})

        tasks = [
            {"taskId": "czhf", "title": "充值满10元", "status": 0},
            {"taskId": "ll_x", "title": "浏览页面", "status": 0},
        ]
        lines = []
        with mock.patch.object(W.time, "sleep"):
            W.finish_tasks(FS(), "ref", tasks, lines)
        self.assertEqual(len(calls), 1, "只应上报可代做任务")
        self.assertTrue(calls[0][0].endswith("/signFinishTask"))
        self.assertEqual(calls[0][1], {"taskId": "ll_x"})

    def test_draw_all_uses_current_puzzle_and_stops_when_empty(self):
        import cmcc_wed as W
        calls = []
        state = {"drawTimes": 1, "activeIndex": 2, "pictureList": {"2": {"a": "0"}}}

        class FS:
            def post(self, url, json=None, headers=None, timeout=None):
                calls.append((url, json))
                if url.endswith("queryPictureActInfo"):
                    return FakeHttpResp({"code": "0", "data": state})
                if url.endswith("drawPicture"):
                    state["drawTimes"] = 0
                    return FakeHttpResp({"code": "0", "data": {"prize": {"prizeId": "p1"}}})
                return FakeHttpResp({"code": "0", "data": {}})

        lines = []
        with mock.patch.object(W.time, "sleep"):
            W.draw_all(FS(), "ref", lines)
        draws = [c for c in calls if c[0].endswith("/drawPicture")]
        self.assertEqual(len(draws), 1)
        self.assertEqual(draws[0][1], {"round": "dp2"},
                         "必须抽当前 activeIndex 对应的档位")

    def test_draw_all_keeps_chances_when_puzzle_complete(self):
        import cmcc_wed as W
        calls = []

        class FS:
            def post(self, url, json=None, headers=None, timeout=None):
                calls.append(url)
                return FakeHttpResp({"code": "0", "data": {
                    "drawTimes": 5, "activeIndex": 1,
                    "pictureList": {"1": {"a": "1", "b": "1"}}}})

        lines = []
        with mock.patch.object(W.time, "sleep"):
            W.draw_all(FS(), "ref", lines)
        self.assertFalse([c for c in calls if c.endswith("/drawPicture")],
                         "拼图已集齐时不该再消耗次数")
        self.assertTrue(any("已集齐" in l for l in lines))

    def test_receive_ready_uses_round_mapping(self):
        import cmcc_wed as W
        calls = []

        class FS:
            def post(self, url, json=None, headers=None, timeout=None):
                calls.append((url, json))
                return FakeHttpResp({"code": "0", "data": {
                    "actPrizes": [{"prizeName": "95折话费券"}]}})

        lines = []
        with mock.patch.object(W.time, "sleep"):
            W.receive_ready(FS(), "ref",
                            {"pictureList": {"1": {"a": "1"}}}, lines)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][0].endswith("/receiveNew"))
        self.assertEqual(calls[0][1], {"round": "r6"})
        self.assertTrue(any("领取成功" in l for l in lines))

    def test_dry_run_never_writes(self):
        import cmcc_wed as W
        calls = []

        class FS:
            def post(self, url, json=None, headers=None, timeout=None):
                calls.append(url)
                if url.endswith("queryPictureActInfo"):
                    return FakeHttpResp({"code": "0", "data": {
                        "drawTimes": 2, "activeIndex": 1,
                        "pictureList": {"1": {"a": "1"}}}})
                if url.endswith("taskList"):
                    return FakeHttpResp({"code": "0", "data": [
                        {"taskId": "ll_x", "title": "浏览", "status": 0}]})
                return FakeHttpResp({"code": "0", "data": {}})

        cfg = cmcc_sign.Config.__new__(cmcc_sign.Config)
        cfg.phone = "13800001234"
        cfg.app_token = "x"
        with mock.patch.object(W, "exchange_session", return_value=(FS(), "ref")):
            lines = W.run(cfg, dry_run=True)
        writes = [c for c in calls
                  if c.endswith("/signFinishTask") or c.endswith("/drawPicture")
                  or c.endswith("/receiveNew")]
        self.assertEqual(writes, [], "dry-run 不能做任何写操作")
        self.assertTrue(any("dry-run" in l for l in lines))

    def test_run_all_supports_wed_only(self):
        """周三充值日要能从批量运行器单独触发。"""
        calls = []

        def fake_run_script(script, conf, args, timeout):
            calls.append((script.name, list(args)))
            return conf.stem, True, 1.0, "ok"

        # configs/ 带凭证、不进仓库，CI 上是空的；给一个临时目录放一份假配置
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"CMCC_ENABLE_WIP": "wed"})
        env.start()
        self.addCleanup(env.stop)
        base = Path(tmp.name)
        (base / "configs").mkdir()
        (base / "configs" / "1234.json").write_text('{"phone": "13800001234"}', encoding="utf-8")
        (base / "cmcc_wed.py").write_text("", encoding="utf-8")
        with mock.patch.object(run_all, "run_script", side_effect=fake_run_script), \
                mock.patch.object(run_all, "BASE", base), \
                mock.patch.object(sys, "argv", ["run_all.py", "--wed-only", "--dry-run"]):
            run_all.main()
        self.assertTrue(calls, "wed-only 应至少跑一个账号")
        for name, args in calls:
            self.assertEqual(name, "cmcc_wed.py")
            self.assertIn("--dry-run", args)


class TestSeckillLeaveStockNotSoldOut(unittest.TestCase):
    """leaveStock 归零 ≠ 售罄（2026-11-21 12:36 实测）。

    当时 4167 的 leaveStock 已经是 0.0，redeem 依然返回 SUCCESS 并真拿到券。
    所以任何「库存为 0 就放弃」的分支都会白丢一张券，必须没有。
    """

    def _zone(self, leave_stock, status=None):
        return {"id": 6, "startTime": "1795233600000", "endTime": "1795237200000",
                "prize": {"id": "2021015394", "name": "1元话费券",
                          "leaveStock": leave_stock, "status": status}}

    def _window(self):
        """返回 (start_srv_ms, deadline_srv_ms)：以「当前时刻」为基准。

        不能写死 12:00/13:00 的绝对时间戳——那些时刻一过，
        fire_redeem 会直接判定「场次窗口已结束」而提前返回，
        用例就会变成跟运行时刻挂钩的假失败。
        """
        now_ms = int(time.time() * 1000)
        return now_ms - 60_000, now_ms + 3_600_000

    def test_fire_redeem_does_not_stop_when_leave_stock_is_zero(self):
        """循环内的库存核对不得因 leaveStock=0 而停手。"""
        import cmcc_seckill as SK
        zone = self._zone(0.0)
        start_ms, deadline_ms = self._window()
        calls = {"n": 0}

        def fake_post(s, referer, url, payload=None):
            calls["n"] += 1
            return {"code": "SUCCESS", "status": None,
                    "data": {"prizeName": "1元话费券"}}

        with mock.patch.object(SK, "api_post", side_effect=fake_post), \
                mock.patch.object(SK, "query_stock", return_value=0.0), \
                mock.patch.object(SK.time, "sleep", lambda d: None):
            resp, reason = SK.fire_redeem(
                None, "R", zone, interval=0.0, max_attempts=3,
                deadline_srv_ms=deadline_ms, offset_ms=0.0,
                start_srv_ms=start_ms)
        self.assertEqual(reason, "SUCCESS",
                         "leaveStock=0 时仍应继续打 redeem 并拿到 SUCCESS")
        self.assertIsNotNone(resp)

    def test_fire_redeem_reports_not_sold_out(self):
        """打满次数后的失败原因不得写成「库存已抢完」这种误导性文案。"""
        import cmcc_seckill as SK
        zone = self._zone(0.0)
        start_ms, deadline_ms = self._window()

        def fake_post(s, referer, url, payload=None):
            return {"code": "FAILED", "status": "TRAFFIC_LIMITED", "msg": "参与人数太多"}

        with mock.patch.object(SK, "api_post", side_effect=fake_post), \
                mock.patch.object(SK, "query_stock", return_value=0.0), \
                mock.patch.object(SK.time, "sleep", lambda d: None):
            resp, reason = SK.fire_redeem(
                None, "R", zone, interval=0.0, max_attempts=2,
                deadline_srv_ms=deadline_ms, offset_ms=0.0,
                start_srv_ms=start_ms)
        self.assertNotIn("抢完", reason, "失败原因不能断言库存已被抢完")

    def test_prize_is_recorded_as_directly_redeemable_award(self):
        """秒杀中的 1 元话费券要进收获台账，且按「无门槛可直接兑换」归类。"""
        import cmcc_seckill as SK
        import common as C
        cfg = cmcc_sign.Config.__new__(cmcc_sign.Config)
        cfg.phone = "13800001234"
        zone = self._zone(0.0)
        resp = {"code": "SUCCESS", "data": {"prizeName": "1元话费券"}}
        with tempfile.TemporaryDirectory() as d:
            awards = Path(d) / "awards.json"
            with mock.patch.object(C, "AWARDS_FILE", awards):
                name = SK.record_seckill_prize(resp, cfg, zone)
                recs = C.load_awards()
        self.assertEqual(name, "1元话费券")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["kind"], "fee")
        self.assertFalse(recs[0]["need_recharge"], "1 元话费券无门槛，应可直接兑换")
        self.assertEqual(recs[0]["source"], "每周秒杀")


class TestSeckillSessionRetry(unittest.TestCase):
    """秒杀：启动时没会话不再直接退出，而是重试到开抢前。"""

    def test_parse_fire_at_uses_todays_clock(self):
        import cmcc_seckill as SK
        ts = SK.parse_fire_at("11:59:50", datetime(2026, 11, 20, 0, 0, 0))
        dt = datetime.fromtimestamp(ts)
        self.assertEqual((dt.hour, dt.minute, dt.second), (11, 59, 50))

    def test_session_deadline_covers_grace_after_fire(self):
        import cmcc_seckill as SK
        # 注意：session_deadline_for 内部用「今天」的 11:59:50，
        # 所以基准也必须取今天，否则换个日期这条用例就假失败。
        base = SK.parse_fire_at("11:59:50")
        self.assertAlmostEqual(SK.session_deadline_for("11:59:50", now=base - 100),
                               base + SK.SESSION_GRACE_AFTER_FIRE, delta=1)
        self.assertAlmostEqual(SK.session_deadline_for("", now=1000.0),
                               1000.0 + SK.DEFAULT_SESSION_WAIT, delta=1)

    def test_retry_keeps_going_until_session_appears(self):
        import cmcc_seckill as SK
        clock = {"t": 1000.0}
        calls = {"n": 0}

        def fake_exchange(cfg):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("appTokenLogin 失败: FAILED —— 票据已过期")
            return ("S", "R")

        cfg = cmcc_sign.Config.__new__(cmcc_sign.Config)
        cfg.phone = "13800001234"
        cfg.app_token = "x"
        cfg.config_path = ""
        with mock.patch.object(SK, "load_session", return_value=None), \
                mock.patch.object(SK, "save_session", lambda *a, **k: None), \
                mock.patch.object(SK, "exchange_session", side_effect=fake_exchange):
            s, ref, latest = SK.acquire_session_with_retry(
                cfg, deadline=1100.0, retry_interval=15.0,
                now_fn=lambda: clock["t"],
                sleep_fn=lambda d: clock.__setitem__("t", clock["t"] + d))
        self.assertEqual(calls["n"], 2, "第一次失败后必须继续重试")
        self.assertEqual((s, ref), ("S", "R"))

    def test_retry_gives_up_after_deadline(self):
        import cmcc_seckill as SK
        clock = {"t": 1000.0}
        calls = {"n": 0}

        def always_fail(cfg):
            calls["n"] += 1
            raise RuntimeError("票据已过期")

        cfg = cmcc_sign.Config.__new__(cmcc_sign.Config)
        cfg.phone = "13800001234"
        cfg.app_token = "x"
        cfg.config_path = ""
        with mock.patch.object(SK, "load_session", return_value=None), \
                mock.patch.object(SK, "exchange_session", side_effect=always_fail):
            with self.assertRaises(RuntimeError) as ctx:
                SK.acquire_session_with_retry(
                    cfg, deadline=1060.0, retry_interval=15.0,
                    now_fn=lambda: clock["t"],
                    sleep_fn=lambda d: clock.__setitem__("t", clock["t"] + d))
        self.assertGreaterEqual(calls["n"], 2, "截止前应尝试多次")
        self.assertIn("票据已过期", str(ctx.exception))

    def test_waiting_process_picks_up_newly_imported_har(self):
        """等待期间导入的新 HAR 必须被下一轮重试读到（内存旧票据不算数）。"""
        import cmcc_seckill as SK
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "c.json"
            path.write_text(json.dumps(
                {"app_token": "old-token", "phone": "13800001234"}), encoding="utf-8")
            env = dict(os.environ)
            env.pop("CMCC_APP_TOKEN", None)
            env.pop("CMCC_PHONE", None)
            with mock.patch.dict(os.environ, env, clear=True):
                cfg = cmcc_sign.Config(str(path))
                self.assertEqual(cfg.app_token, "old-token")
                path.write_text(json.dumps(
                    {"app_token": "new-token", "phone": "13800001234"}), encoding="utf-8")
                fresh = SK.reload_config(cfg)
                self.assertEqual(fresh.app_token, "new-token",
                                 "重试时必须重读配置文件才能用上新票据")


class TestExtendedActivitiesWiring(unittest.TestCase):
    """拓展活动三个（周六游戏中心 / 追剧 / 玩游戏抽话费）此前写好却没人调用。"""

    def test_games_only_passes_games_to_qwhd(self):
        """--games-only 必须把 --games 透传给 cmcc_sign.py，否则等于没开。"""
        cmds = []
        fake = lambda cmd, **kw: (cmds.append(cmd),
                                   types.SimpleNamespace(returncode=0, stdout="ok", stderr=""))[1]
        with tempfile.TemporaryDirectory() as tmp:
            platforms = {k: dict(v) for k, v in run_all.PLATFORMS.items()}
            platforms["qwhd"]["dir"] = _fake_config_dir(tmp, "configs")
            platforms["bass"]["dir"] = _fake_config_dir(tmp, "configs_fj")
            # 漳州翻卡也读 configs/，不隔离就会拿到本机真实账号（地区已识别 → 多出命令）
            platforms["zhangzhou"]["dir"] = _fake_config_dir(tmp, "configs_zz")
            with mock.patch.object(run_all, "PLATFORMS", platforms), \
                 mock.patch.object(run_all.subprocess, "run", fake), \
                 mock.patch.object(sys, "argv", ["run_all.py", "--games-only"]), \
                 mock.patch.object(run_all, "notify"), \
                 mock.patch.object(run_all, "mark_today_done"), \
                 redirect_stdout(io.StringIO()):
                run_all.main()
        self.assertTrue(cmds)
        for c in cmds:
            self.assertIn("cmcc_sign.py", c[1])
            self.assertIn("--games", c)

    def test_games_only_skips_bass(self):
        """拓展活动只在 qwhdhub 侧，不能顺带把 BASS 也跑了。"""
        cmds = []
        fake = lambda cmd, **kw: (cmds.append(cmd),
                                   types.SimpleNamespace(returncode=0, stdout="ok", stderr=""))[1]
        with tempfile.TemporaryDirectory() as tmp:
            platforms = {k: dict(v) for k, v in run_all.PLATFORMS.items()}
            platforms["qwhd"]["dir"] = _fake_config_dir(tmp, "configs")
            platforms["bass"]["dir"] = _fake_config_dir(tmp, "configs_fj")
            # 漳州翻卡也读 configs/，不隔离就会拿到本机真实账号（地区已识别 → 多出命令）
            platforms["zhangzhou"]["dir"] = _fake_config_dir(tmp, "configs_zz")
            with mock.patch.object(run_all, "PLATFORMS", platforms), \
                 mock.patch.object(run_all.subprocess, "run", fake), \
                 mock.patch.object(sys, "argv", ["run_all.py", "--games-only"]), \
                 mock.patch.object(run_all, "notify"), \
                 mock.patch.object(run_all, "mark_today_done"), \
                 redirect_stdout(io.StringIO()):
                run_all.main()
        self.assertFalse([c for c in cmds if "cmcc_fj.py" in c[1]],
                         "--games-only 不应触发 BASS")

    def test_lottery_respects_window(self):
        """不在窗口期只报余额，不消耗抽奖次数。"""
        import cmcc_extra as EX
        calls = []

        def fake_api_call(s, referer, method, path, body=None):
            calls.append(path)
            if path.startswith("/qwhdhub/diyLottery/period/remain/"):
                return {"code": "SUCCESS", "data": {"remainGameVal": 100, "remain": 5}}
            return {"code": "SUCCESS", "data": [{"prizeName": "x"}]}

        cfg = {"component": "c", "wallet_key": "remainGameVal", "cost": 10,
               "count_key": "remain", "weekday": 6, "start_hour": 12,
               "label": "游戏币"}
        with mock.patch.object(EX, "api_call", side_effect=fake_api_call), \
                mock.patch.object(EX.time, "sleep"):
            # 周三 10:00 → 未到窗口
            with mock.patch.object(EX, "datetime") as fake_dt:
                fake_dt.now.return_value = datetime(2026, 11, 18, 10, 0, 0)
                out, _won = EX.run_lottery(None, "ref", cfg, dry_run=False)
        self.assertIn("未到窗口", out)
        self.assertFalse([c for c in calls if "lotterySafely" in c],
                         "窗口外不得消耗抽奖次数")

    def test_lottery_draws_inside_window(self):
        """窗口期内余额足够就要真的抽。"""
        import cmcc_extra as EX
        calls = []

        def fake_api_call(s, referer, method, path, body=None):
            calls.append(path)
            if path.startswith("/qwhdhub/diyLottery/period/remain/"):
                return {"code": "SUCCESS", "data": {"remainGameVal": 30, "remain": 5}}
            return {"code": "SUCCESS", "data": [{"prizeName": "话费券"}]}

        cfg = {"component": "c", "wallet_key": "remainGameVal", "cost": 10,
               "count_key": "remain", "weekday": 6, "start_hour": 12,
               "label": "游戏币"}
        with mock.patch.object(EX, "api_call", side_effect=fake_api_call), \
                mock.patch.object(EX.time, "sleep"), \
                mock.patch.object(EX, "datetime") as fake_dt:
            fake_dt.now.return_value = datetime(2026, 11, 21, 13, 0, 0)  # 周六 13:00
            out, _won = EX.run_lottery(None, "ref", cfg, dry_run=False)
        self.assertIn("已抽", out)
        self.assertEqual(len([c for c in calls if "lotterySafely" in c]), 3)

    def test_lottery_prize_is_recorded_in_awards(self):
        """周六活动抽中的奖品必须进到账台账。

        之前 run_lottery 只把奖品名拼进日志字符串，从不调 record_award，
        导致游戏中心抽到的流量券完全不入账。守住这个 bug。
        """
        import cmcc_extra as EX

        def fake_api_call(s, referer, method, path, body=None):
            if path.startswith("/qwhdhub/diyLottery/period/remain/"):
                return {"code": "SUCCESS", "data": {"remainGameVal": 30, "remain": 5}}
            return {"code": "SUCCESS", "data": [{"prizeName": "100MB流量日包券"}]}

        cfg = {"component": "c", "wallet_key": "remainGameVal", "cost": 10,
               "count_key": "remain", "weekday": 6, "start_hour": 12,
               "label": "游戏币"}
        with mock.patch.object(EX, "api_call", side_effect=fake_api_call), \
                mock.patch.object(EX.time, "sleep"), \
                mock.patch.object(EX, "datetime") as fake_dt, \
                mock.patch.object(EX, "record_award") as rec:
            fake_dt.now.return_value = datetime(2026, 11, 21, 13, 0, 0)
            _out, won = EX.run_lottery(None, "ref", cfg, dry_run=False,
                                       account="13900005678")
            self.assertEqual(len(won), 3)
            self.assertEqual(rec.call_count, 3)
            args = rec.call_args[0]
            self.assertEqual(args[0], "13900005678")
            self.assertEqual(args[1], "游戏币")
            self.assertEqual(args[2], "100MB流量日包券")

    def test_video_lottery_source_label(self):
        """追剧领福利的抽奖奖品来源写成明确的活动名，不再是含糊的「次数」。"""
        import cmcc_extra as EX
        self.assertEqual(EX.ACTS["video"]["lottery"]["label"], "追剧领福利")

    def test_record_award_allow_dup(self):
        """抽奖一次中多张相同奖品时，每张都要记；默认仍按分钟去重。"""
        import common
        with tempfile.TemporaryDirectory() as td:
            real = common.AWARDS_FILE
            common.AWARDS_FILE = Path(td) / "awards.json"
            try:
                for _ in range(3):
                    common.record_award("13900005678", "游戏币", "2元话费加赠券")
                st = json.loads(common.AWARDS_FILE.read_text(encoding="utf-8"))
                self.assertEqual(len(st["records"]), 1, "默认应去重")

                common.AWARDS_FILE.unlink()
                for _ in range(3):
                    common.record_award("13900005678", "游戏币", "2元话费加赠券",
                                        allow_dup=True)
                st = json.loads(common.AWARDS_FILE.read_text(encoding="utf-8"))
                self.assertEqual(len(st["records"]), 3, "allow_dup 应全部记账")
            finally:
                common.AWARDS_FILE = real

    def test_xtoken_fallback_extracts_qwhd_token(self):
        """HAR 里没有 appTokenLogin 时，用请求头的 x-token 兜底。

        用户抓包时 APP 已是登录态，不会重发 appTokenLogin，
        但每个 wx.10086.cn 请求都带 x-token 头，里面就是同一张票据。
        """
        import har_import as HI
        har = json.dumps({"log": {"version": "1.2", "entries": [
            {"startedDateTime": "2026-11-21T11:24:58.159509Z",
             "request": {"method": "GET",
                         "url": "https://wx.10086.cn/qwhdhub/api/mark/user/info",
                         "headers": [
                             {"name": "x-token", "value":
                              "JSESSIONID=aaa; UID=bbb; Comment=SessionServer-unity; "
                              "Path=/;HTTPOnly; ticketID=SuZhou"}],
                         "postData": {"text": "{}"}},
             "response": {"content": {"text":
                 '{"code":"SUCCESS","data":{"nickName":"139****5678"}}'}}},
        ]}})
        p = HI.parse_har_text(har)
        self.assertEqual(len(p["qwhd"]), 1)
        phone, info = list(p["qwhd"].items())[0]
        self.assertTrue(info.get("from_xtoken"))
        self.assertIn("JSESSIONID", info["token"])
        self.assertEqual(phone, "139XXXX5678")
        self.assertEqual(p.get("masked"), "139****5678")

    def test_xtoken_placeholder_matches_existing_config(self):
        """脱敏占位号要能按前3+后4匹配到 configs/ 里的完整号码。"""
        import har_import as HI
        # 造一个临时 configs 目录，避免依赖真实账号配置
        with tempfile.TemporaryDirectory() as td:
            real = HI.BASE
            HI.BASE = Path(td)
            try:
                (Path(td) / "configs").mkdir()
                (Path(td) / "configs" / "5678.json").write_text(
                    json.dumps({"phone": "13900005678"}), encoding="utf-8")
                self.assertEqual(HI._match_existing_phone("139XXXX5678"),
                                 "13900005678")
                self.assertEqual(HI._match_existing_phone("199XXXX0000"), "")
                self.assertEqual(HI._match_existing_phone("13900005678"), "")
            finally:
                HI.BASE = real

    def test_every_activity_with_opportunity_has_lottery(self):
        """凡是有抽奖机会的活动都必须配 lottery，否则机会白攒。

        掼蛋挑战赛（game666）三条任务给 1+1+2 次机会，之前只做任务、
        没配 lottery，实测 3239 攒到 4 次未抽 —— 等于做了任务没领奖。
        """
        import cmcc_extra as EX
        act = EX.ACTS["game666"]
        self.assertIn("lottery", act, "掼蛋活动漏了抽奖配置")
        lot = act["lottery"]
        self.assertEqual(lot["component"], act["task_component"])
        # 实测 period/remain 返回 {winRemain:3, remain:0}，可用次数在 winRemain，
        # remain 恒为 0。误配成 remain 会让机会一直被当成余额 0 白白浪费。
        self.assertEqual(lot["wallet_key"], "winRemain")
        self.assertEqual(lot["cost"], 1)
        # 掼蛋是随时可抽，不该被 weekday/start_hour 卡住
        self.assertNotIn("weekday", lot)

    def test_video_lottery_uses_win_remain(self):
        """追剧领福利的可用次数也在 winRemain，不能再误配成 remain。

        2026-12-06 HAR 与实测：period/remain 返回 {winRemain:4, remain:0}，
        配成 remain 会让攒下的抽奖机会永远读成 0 白白浪费。
        """
        import cmcc_extra as EX
        lot = EX.ACTS["video"]["lottery"]
        self.assertEqual(lot["wallet_key"], "winRemain")
        self.assertEqual(lot["cost"], 1)

    def test_game_coin_lottery_is_all_week(self):
        """游戏币抽奖全时段开放，不能被 weekday=6 卡住。

        2026-11-22（周日）14:25 实测 4167 抽了 8 次，命中
        prizePool=「非周六抽奖奖池」，6 中 2 空。原 weekday=6/start_hour=12
        会让它非周六一次都不抽，白攒币到 31 天清零。
        """
        import cmcc_extra as EX
        lot = EX.ACTS["saturday"]["lottery"]
        self.assertNotIn("weekday", lot, "游戏币不该再限制周六")
        self.assertNotIn("start_hour", lot, "游戏币不该再限制 12:00 起")
        self.assertEqual(lot["wallet_key"], "remainGameVal")
        self.assertEqual(lot["cost"], 10)

    def test_lottery_continues_after_no_win(self):
        """NO_WON 是正常「没中奖」，照样扣了币，不能中断剩余次数。

        之前遇到 NO_WON 直接 break，剩余可抽次数白留着，等于少抽。
        """
        import cmcc_extra as EX
        draws = []

        def fake_api_call(s, referer, method, path, body=None):
            if path.startswith("/qwhdhub/diyLottery/period/remain/"):
                return {"code": "SUCCESS", "data": {"remainGameVal": 50, "remain": 5}}
            draws.append(path)
            # 第 2 次不中，其余中奖
            if len(draws) == 2:
                return {"code": "NO_WON", "msg": "未中奖"}
            return {"code": "SUCCESS", "data": [{"prizeName": "100MB流量日包券"}]}

        cfg = {"component": "c", "wallet_key": "remainGameVal", "cost": 10,
               "count_key": "remain", "weekday": 6, "start_hour": 12,
               "label": "游戏币"}
        with mock.patch.object(EX, "api_call", side_effect=fake_api_call), \
                mock.patch.object(EX.time, "sleep"), \
                mock.patch.object(EX, "datetime") as fake_dt, \
                mock.patch.object(EX, "record_award"):
            fake_dt.now.return_value = datetime(2026, 11, 21, 13, 0, 0)
            out, won = EX.run_lottery(None, "ref", cfg, dry_run=False)
        # 余额 50 / 10 = 5 次，上限 5 → 必须抽满 5 次，不能在第 2 次就停
        self.assertEqual(len(draws), 5)
        self.assertIn("未中奖", out)
        # 中奖列表只含真中奖的，未中奖不进台账
        self.assertEqual(len(won), 4)
        self.assertNotIn("未中奖", won)

    def test_daily_report_groups_by_account_and_sums(self):
        """今日战报：按账号分组、算流量/话费合计，且不列被忽略的券。"""
        import common
        with tempfile.TemporaryDirectory() as td:
            real = common.AWARDS_FILE
            common.AWARDS_FILE = Path(td) / "awards.json"
            try:
                common.atomic_write_json(common.AWARDS_FILE, {"records": [
                    {"at": "2026-11-21 10:00:00", "account": "13900005678",
                     "source": "环闽寻宝", "name": "1GB流量日包券", "kind": "flow", "size_mb": 1024.0},
                    {"at": "2026-11-21 11:00:00", "account": "13900005678",
                     "source": "每周秒杀", "name": "1元话费券", "kind": "fee", "yuan": 1.0},
                    {"at": "2026-11-21 12:00:00", "account": "13800138000",
                     "source": "环闽寻宝", "name": "7GB流量券包", "kind": "flow", "size_mb": 7168.0},
                    # 话费加赠券属 ignored：不算数也不该出现在正文里
                    {"at": "2026-11-21 13:00:00", "account": "13800138000",
                     "source": "消消乐", "name": "5元话费加赠券", "kind": "fee", "yuan": 5.0, "ignored": True},
                    # 别的日期不算今天
                    {"at": "2026-11-20 13:00:00", "account": "13900005678",
                     "source": "x", "name": "昨天的券"},
                ]})
                title, body = common.daily_report("2026-11-21")
                self.assertIn("2026-11-21", title)
                self.assertIn("5678", body)
                self.assertIn("8000", body)
                self.assertIn("8.00 GB", body)       # 1GB + 7GB
                self.assertIn("1 元", body)
                self.assertNotIn("加赠券", body)      # ignored 不列明细
                self.assertNotIn("昨天的券", body)
                # 手机号不能整串出现在推送正文里
                self.assertNotIn("13900005678", body)
            finally:
                common.AWARDS_FILE = real


    def test_dashboard_has_games_page_and_action(self):
        html = dashboard.load_frontend_bundle()
        self.assertIn('id="p-activities"', html)
        self.assertIn('data-act-group="extra"', html)
        self.assertIn("games_run", html)
        self.assertIn('id="gmFile"', html)
        self.assertIn("MobileMorning", html)  # 拓展活动已并进晨间一站式任务
        src = (ROOT / "dashboard.py").read_text(encoding="utf-8")
        self.assertIn('"games_run": _act_games_run', src)
        self.assertIn("MobileMorning", src)

    def test_morning_bat_is_crlf_and_ascii_comments(self):
        p = ROOT / "run_morning.bat"
        self.assertTrue(p.exists(), "缺少 run_morning.bat")
        data = p.read_bytes()
        self.assertIn(b"\r\n", data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if s.lower().startswith("rem"):
                self.assertTrue(s.isascii(), f"rem 注释含非 ASCII：{s}")

    def test_app_keepalive_bat_runs_app_keepalive(self):
        p = ROOT / "run_app_keepalive.bat"
        self.assertTrue(p.exists(), "缺少 run_app_keepalive.bat")
        data = p.read_bytes()
        self.assertIn(b"\r\n", data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        text = p.read_text(encoding="utf-8", errors="replace")
        self.assertIn("run_all.py --app-keepalive", text)
        self.assertIn("logs\\app_keepalive.log", text)


class TestDailyReportSavedTime(unittest.TestCase):
    """战报里的「替你省了多少时间」：去重口径、扣脚本耗时、不为负。"""

    def _report(self, awards, runs=None):
        import common
        with tempfile.TemporaryDirectory() as td:
            real_aw, real_runs = common.AWARDS_FILE, common.RUNS_FILE
            common.AWARDS_FILE = Path(td) / "awards.json"
            common.RUNS_FILE = Path(td) / "runs.json"
            try:
                common.atomic_write_json(common.AWARDS_FILE, {"records": awards})
                common.atomic_write_json(common.RUNS_FILE, runs or [])
                return common.daily_report("2026-11-21")
            finally:
                common.AWARDS_FILE, common.RUNS_FILE = real_aw, real_runs

    def test_same_account_same_source_counts_once(self):
        """同一号连抽 10 次只算一次手动操作，不能按笔数把省的时间吹大。"""
        awards = [
            {"at": "2026-11-21 10:0%d:00" % i, "account": "13900005678",
             "source": "天天大转盘", "name": "100MB流量日包券",
             "kind": "flow", "size_mb": 100.0}
            for i in range(10)
        ]
        _title, body = self._report(awards)
        # 一个 (账号, 来源) = 大转盘 4 分钟，脚本 0 分钟 → 省 4 分钟
        self.assertIn("替你省了约 4 分钟", body)
        self.assertIn("手动做约 4 分钟", body)

    def test_different_sources_count_separately(self):
        """不同来源算不同手动操作；来源不同但同号也要分别计。"""
        awards = [
            {"at": "2026-11-21 10:00:00", "account": "13900005678",
             "source": "游戏币", "name": "100MB流量日包券", "kind": "flow", "size_mb": 100.0},
            {"at": "2026-11-21 11:00:00", "account": "13900005678",
             "source": "追剧领福利", "name": "500MB流量日包券", "kind": "flow", "size_mb": 500.0},
            {"at": "2026-11-21 12:00:00", "account": "13800138000",
             "source": "游戏币", "name": "100MB流量日包券", "kind": "flow", "size_mb": 100.0},
        ]
        _title, body = self._report(awards)
        # 游戏币5 + 追剧5 + 游戏币5 = 15 分钟
        self.assertIn("手动做约 15 分钟", body)
        self.assertIn("替你省了约 15 分钟", body)

    def test_script_seconds_are_subtracted_and_readonly_ignored(self):
        """真实执行耗时要扣掉；只读刷新/失败轮次不算脚本耗时。"""
        awards = [
            {"at": "2026-11-21 10:00:00", "account": "13900005678",
             "source": "秒杀", "name": "1元话费券", "kind": "fee", "yuan": 1.0},
        ]
        runs = [
            {"ts": "2026-11-21 10:00:00", "label": "秒杀", "sec": 120, "ok": True},
            {"ts": "2026-11-21 10:01:00", "label": "刷新全部账号状态（只读检查）",
             "sec": 600, "ok": True},
            {"ts": "2026-11-21 10:02:00", "label": "秒杀", "sec": 999, "ok": False},
            {"ts": "2026-11-20 10:00:00", "label": "秒杀", "sec": 999, "ok": True},
        ]
        _title, body = self._report(awards, runs)
        # 秒杀手动 10 分钟 - 脚本 120 秒 = 8 分钟；只读/失败/昨天都不扣
        self.assertIn("脚本跑了 2.0 分钟", body)
        self.assertIn("替你省了约 8 分钟", body)

    def test_saved_time_never_negative(self):
        """脚本比手动还慢时也不能出现「省了 -X 分钟」。"""
        awards = [
            {"at": "2026-11-21 10:00:00", "account": "13900005678",
             "source": "签到", "name": "100MB流量日包券", "kind": "flow", "size_mb": 100.0},
        ]
        runs = [{"ts": "2026-11-21 10:00:00", "label": "签到领福利",
                 "sec": 1800, "ok": True}]
        _title, body = self._report(awards, runs)
        self.assertIn("替你省了约 0 分钟", body)
        self.assertNotIn("省了约 -", body)

    def test_ignored_awards_do_not_count(self):
        """被忽略的券不算手动操作。"""
        awards = [
            {"at": "2026-11-21 10:00:00", "account": "13900005678",
             "source": "签到", "name": "5元话费加赠券", "kind": "fee",
             "yuan": 5.0, "ignored": True},
            {"at": "2026-11-21 11:00:00", "account": "13900005678",
             "source": "追剧领福利", "name": "100MB流量日包券", "kind": "flow", "size_mb": 100.0},
        ]
        _title, body = self._report(awards)
        self.assertIn("手动做约 5 分钟", body)

    def test_broken_runs_file_does_not_break_report(self):
        """runs.json 读不了也不能让战报发不出去。"""
        import common
        with tempfile.TemporaryDirectory() as td:
            real_aw, real_runs = common.AWARDS_FILE, common.RUNS_FILE
            common.AWARDS_FILE = Path(td) / "awards.json"
            common.RUNS_FILE = Path(td) / "runs.json"
            try:
                common.atomic_write_json(common.AWARDS_FILE, {"records": [
                    {"at": "2026-11-21 10:00:00", "account": "13900005678",
                     "source": "签到", "name": "100MB流量日包券",
                     "kind": "flow", "size_mb": 100.0}]})
                common.RUNS_FILE.write_text("{坏文件", encoding="utf-8")
                _title, body = common.daily_report("2026-11-21")
                self.assertIn("替你省了约 3 分钟", body)
            finally:
                common.AWARDS_FILE, common.RUNS_FILE = real_aw, real_runs


class TestHiddenTaskLauncher(unittest.TestCase):
    """计划任务不该再闪黑窗口：走 pythonw + run_hidden.py。"""

    def test_launcher_uses_create_no_window(self):
        """启动器必须带 CREATE_NO_WINDOW，否则子进程还是会开控制台。"""
        import run_hidden
        self.assertEqual(run_hidden.CREATE_NO_WINDOW, 0x08000000)
        seen = {}

        class FakeProc:
            returncode = 0

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            seen["flags"] = kw.get("creationflags")
            return FakeProc()

        with mock.patch.object(run_hidden.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(sys, "argv", ["run_hidden.py", r"D:////x////run.bat"]):
            rc = run_hidden.main()
        self.assertEqual(rc, 0)
        self.assertEqual(seen["cmd"][:2], ["cmd.exe", "/c"])
        self.assertEqual(seen["flags"], run_hidden.CREATE_NO_WINDOW)

    @unittest.skipUnless(os.name == "nt", "计划任务只在 Windows 上注册，Linux 上没有 pythonw.exe")
    def test_dashboard_sched_uses_hidden_launcher(self):
        """控制台注册任务时必须走 pythonw + run_hidden.py，而不是直接跑 bat。"""
        captured = []

        class FakeRunner:
            def start(self, label, cmd, **kw):
                captured.append(cmd[-1])
                return {"ok": True}

            def kill(self):
                return {"ok": True}

        real = dashboard.RUNNER
        dashboard.RUNNER = FakeRunner()
        try:
            dashboard.do_action({"action": "sched_reg", "kind": "morning", "time": "11:40"})
        finally:
            dashboard.RUNNER = real
        self.assertTrue(captured)
        ps = captured[-1]
        self.assertIn("pythonw.exe", ps)
        self.assertIn("run_hidden.py", ps)
        self.assertNotIn("cmd.exe", ps)

    def test_sched_kind_morning_is_allowed(self):
        """morning 分支（拓展活动已并入）必须在白名单里，界面注册才能成功。"""
        captured = []

        class FakeRunner:
            def start(self, label, cmd, **kw):
                captured.append(cmd[-1])
                return {"ok": True}

            def kill(self):
                return {"ok": True}

        real = dashboard.RUNNER
        dashboard.RUNNER = FakeRunner()
        try:
            r = dashboard.do_action({"action": "sched_reg", "kind": "morning", "time": "11:40"})
        finally:
            dashboard.RUNNER = real
        self.assertTrue(r.get("ok"), r)
        self.assertTrue(captured)

    def test_repeating_triggers_do_not_use_unwritable_property(self):
        """PS 5.1 里 $tr.Repetition 不可写，用它等于没设重复（会退化成每天一次）。"""
        captured = []

        class FakeRunner:
            def start(self, label, cmd, **kw):
                captured.append(cmd[-1])
                return {"ok": True}

            def kill(self):
                return {"ok": True}

        real = dashboard.RUNNER
        dashboard.RUNNER = FakeRunner()
        try:
            with mock.patch.object(dashboard, "IS_WIN", True):
                dashboard.do_action({"action": "sched_reg", "kind": "mail", "time": "00:00"})
        finally:
            dashboard.RUNNER = real
        ps = captured[-1]
        self.assertIn("RepetitionInterval", ps)
        self.assertNotIn("$tr.Repetition=", ps)


class TestFlowbankCycleGate(unittest.TestCase):
    """流量银行周任务只在周初、月任务只在月初才尝试。"""

    def test_weekly_task_due_after_monday(self):
        import cmcc_fj as FJ
        # 本周五完成 → 本周内都不该再试
        self.assertFalse(FJ.fb_due(2, "2026-11-20 00:55", datetime(2026, 11, 20, 19, 0)))
        self.assertFalse(FJ.fb_due(2, "2026-11-20 00:55", datetime(2026, 11, 22, 23, 0)))
        # 下周一 → 新周期，可做
        self.assertTrue(FJ.fb_due(2, "2026-11-20 00:55", datetime(2026, 11, 23, 0, 5)))
        # 周五做、下周一还没到就重复跑，不应误判
        self.assertFalse(FJ.fb_due(2, "2026-11-23 09:00", datetime(2026, 11, 27, 9, 0)))

    def test_monthly_task_due_on_first_day(self):
        import cmcc_fj as FJ
        self.assertFalse(FJ.fb_due(1, "2026-11-20 00:55", datetime(2026, 11, 30, 23, 0)))
        self.assertTrue(FJ.fb_due(1, "2026-11-20 00:55", datetime(2026, 12, 1, 0, 5)))

    def test_unknown_or_missing_record_is_due(self):
        import cmcc_fj as FJ
        self.assertTrue(FJ.fb_due(1, None))                 # 没记录：保守地试
        self.assertTrue(FJ.fb_due(2, "坏格式"))
        self.assertTrue(FJ.fb_due(0, "2026-11-20 00:55"))   # 不限次

    def test_due_tasks_skips_off_cycle_but_finishes_in_progress(self):
        import cmcc_fj as FJ
        recs = {"1": {"last_done": "2026-11-20 08:00"}}
        tasks = [
            {"id": 1, "taskCycle": 2, "completeStatus": "0"},   # 本周已做 → 跳过
            {"id": 2, "taskCycle": 2, "completeStatus": "2"},   # 进行中 → 必须收尾
            {"id": 3, "taskCycle": 1, "completeStatus": "1"},   # 已完成 → 不碰
            {"id": 4, "taskCycle": 1, "completeStatus": "0"},   # 无记录 → 可做
        ]
        todo, skipped = FJ.fb_due_tasks(tasks, recs, now=datetime(2026, 11, 20, 19, 0))
        self.assertEqual([t["id"] for t in todo], [2, 4])
        self.assertEqual([t["id"] for t in skipped], [1])

    def test_force_ignores_cycle(self):
        import cmcc_fj as FJ
        recs = {"1": {"last_done": "2026-11-20 08:00"}}
        tasks = [{"id": 1, "taskCycle": 2, "completeStatus": "0"}]
        todo, skipped = FJ.fb_due_tasks(tasks, recs, now=datetime(2026, 11, 20, 19, 0), force=True)
        self.assertEqual(len(todo), 1)
        self.assertEqual(skipped, [])

    def test_cli_has_fb_all(self):
        src = (ROOT / "cmcc_fj.py").read_text(encoding="utf-8")
        self.assertIn('"--fb-all"', src)
        self.assertIn("fb_due_tasks(", src)

    def test_run_fb_tasks_refreshes_state_after_doing(self):
        """做完任务必须回查一次刷新状态。

        2026-11-23 实测：任务其实全部完成、奖励已到账，但状态文件停在开工前的
        快照（completeStatus=0），控制台一直显示「可做」，被误判成漏跑。
        """
        ok, tracked, output, res = self._run_fb_task_with_final_status("1")
        self.assertTrue(ok)
        self.assertEqual(tracked, [["0"], ["1"]])
        self.assertIn("回查已完成", output)
        self.assertEqual(res["tasks"], 1)

    def test_fb_report_success_with_no_status_change_remains_pending(self):
        ok, tracked, output, res = self._run_fb_task_with_final_status("0")
        self.assertFalse(ok)
        self.assertEqual(tracked, [["0"], ["0"]])
        self.assertIn("上报成功但任务状态未变化", output)
        self.assertNotIn("✓", output)
        self.assertEqual(res["tasks"], 0)

    def test_fb_summary_uses_live_list_or_dates_the_old_cache(self):
        import cmcc_fj as FJ

        cached = {"fj1": {"updated": "2000-01-01 08:00", "tasks": {"12": {"status": "0"}}}}
        with mock.patch.object(FJ, "load_json", return_value=cached):
            self.assertEqual(FJ.fb_task_summary("fj1", []), "  未完成任务=0 个")
            self.assertEqual(FJ.fb_task_summary("fj1", None),
                             "  未完成任务=1 个（记录于 2000-01-01，可能已过期）")

    def _run_fb_task_with_final_status(self, final_status):
        import argparse
        import cmcc_fj as FJ

        calls = {"fb_tasks": 0}

        def fake_call(s, cfg, key, retries=1, extra=None):
            if key == "fb_tasks":
                calls["fb_tasks"] += 1
                # 第一次：开工前未做；第二次：做完后回查应为已完成
                st = "0" if calls["fb_tasks"] == 1 else final_status
                return {"ok": True, "data": [
                    {"id": 12, "taskCycle": 2, "taskTitle": "浏览领券中心",
                     "taskFlow": "50", "taskFlowUnit": "M", "completeStatus": st}]}
            if key == "fb_index":
                return {"ok": True, "data": {"exchangeFlow": 1600, "exchangeFlowUnit": "MB",
                                             "exchangeFlowValue": 170, "hasTaskToDo": True}}
            return {"ok": True, "data": {}}

        tracked = []
        res = {"tasks": 0, "token": "ok"}
        out = io.StringIO()
        with mock.patch.object(FJ, "pause", lambda *a, **k: None), \
             mock.patch.object(FJ, "call", fake_call), \
             mock.patch.object(FJ, "call_post",
                               lambda *a, **k: {"ok": True, "code": "0000"}), \
             mock.patch.object(FJ, "load_json", lambda *a, **k: {}), \
             mock.patch.object(FJ, "track_fb_tasks",
                               lambda key, tasks: tracked.append([t["completeStatus"] for t in tasks])), \
             mock.patch.object(FJ, "_note_token", lambda *a, **k: None), \
             mock.patch.object(FJ.time, "sleep", lambda *a, **k: None), \
             redirect_stdout(out):
            ok = FJ.run_fb_tasks(None, {}, argparse.Namespace(fb_all=False), res, "fj1")

        return ok, tracked, out.getvalue(), res


# ======================================================================
# 可用性审查（2026-11-20）：修掉「人用不了」的那一批
# ======================================================================

class TestUsabilityFixes(unittest.TestCase):
    """每条对应审查里发现的一个真实阻断/困惑点。"""

    def setUp(self):
        with dashboard._SCHED_LOCK:
            dashboard._SCHED_CACHE.update(at=0.0, data=[], ok=None, th=None)

    # ---- 入口与环境 ----

    def test_dashboard_has_runnable_entry(self):
        """原先模块只有定义没有入口：python dashboard.py 秒退，run_gui.bat 是死路径。"""
        src = (ROOT / "dashboard.py").read_text(encoding="utf-8")
        self.assertIn('if __name__ == "__main__":', src)
        self.assertTrue(callable(dashboard.main))
        self.assertTrue(callable(dashboard.make_server))

    def test_main_serves_and_opens_browser(self):
        started = {}

        class FakeSrv:
            server_address = ("127.0.0.1", 8765)

            def serve_forever(self):
                started["served"] = True

        with mock.patch.object(dashboard, "make_server", lambda: (FakeSrv(), "")), \
                mock.patch.object(dashboard.webbrowser, "open", lambda u: started.update(url=u)), \
                mock.patch.object(dashboard, "preflight", lambda force=False: (True, "")), \
                redirect_stdout(io.StringIO()):
            rc = dashboard.main()
        self.assertEqual(rc, 0)
        self.assertTrue(started.get("served"))
        self.assertIn("8765", started.get("url", ""))

    def test_run_gui_bat_checks_python_and_runs_entry(self):
        data = (ROOT / "run_gui.bat").read_bytes()
        self.assertIn(b"\r\n", data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        text = data.decode("utf-8")
        self.assertIn("where python", text)
        self.assertIn("dashboard.py", text)

    def test_preflight_reports_missing_scripts(self):
        """exe 自带 Python 运行时，缺的只是同目录里的任务脚本。"""
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(dashboard, "_PREFLIGHT", {"at": 0.0, "ok": True, "msg": ""}), \
                mock.patch.object(Path, "is_file", lambda self: False):
            ok, msg = dashboard.preflight(force=True)
        self.assertFalse(ok)
        self.assertIn("脚本", msg)
        self.assertIn("项目根目录", msg)

    def test_preflight_ok_when_scripts_present(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(dashboard, "_PREFLIGHT", {"at": 0.0, "ok": False, "msg": "x"}), \
                mock.patch.object(Path, "is_file", lambda self: True):
            self.assertEqual(dashboard.preflight(force=True), (True, ""))

    def test_preflight_skipped_when_running_from_source(self):
        """源码运行时解释器与 requests 必然可用，不该白起子进程。"""
        with mock.patch.object(dashboard.subprocess, "run", side_effect=AssertionError("不该调用")):
            self.assertEqual(dashboard.preflight(force=True), (True, ""))

    def test_frozen_pythonw_never_points_at_exe(self):
        """冻结态拿 exe 当解释器，会让计划任务每 2 分钟弹一次控制台窗口而 bat 根本没跑。"""
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", r"D:\app\签到控制台.exe"), \
                mock.patch("shutil.which", lambda n: r"C:\py\python.exe" if n == "python" else None):
            pyw = dashboard._pythonw()
        self.assertNotIn("签到控制台.exe", pyw)
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch("shutil.which", lambda n: None):
            self.assertEqual(dashboard._pythonw(), "")
        with mock.patch.object(dashboard, "IS_WIN", True), \
                mock.patch.object(dashboard, "_pythonw", lambda: ""):
            r = dashboard.do_action({"action": "sched_reg", "kind": "morning", "time": "11:40"})
        self.assertFalse(r["ok"])
        self.assertIn("pythonw", r["err"])

    # ---- 忙 / 停止 / 错误文案 ----

    def test_dashboard_reexports_the_shared_task_runner(self):
        self.assertIs(dashboard.TaskRunner, task_runner.TaskRunner)
        self.assertIs(dashboard.RUNNER, task_runner.RUNNER)
        self.assertIs(dashboard.append_run, task_runner.append_run)
        self.assertEqual(dashboard.RUNNER._data_root(), dashboard._data_root())

    def test_busy_action_names_the_running_task(self):
        class BusyRunner:
            running = True
            label = "一键签到（全部平台）"

            def start(self, *a, **k):
                return False

        real = dashboard.RUNNER
        dashboard.RUNNER = BusyRunner()
        try:
            r = dashboard.do_action({"action": "run_all", "platform": "all"})
        finally:
            dashboard.RUNNER = real
        self.assertFalse(r["ok"])
        self.assertIn("一键签到", r["err"])
        self.assertIn("停止", r["err"])

    def test_stop_when_idle_says_so(self):
        r = dashboard.do_action({"action": "stop"})
        self.assertTrue(r["ok"])
        self.assertIn("没有正在运行", r.get("msg", ""))

    def test_kill_terminates_whole_tree_on_windows(self):
        """只杀直接子进程时，run_all 起的孙子进程照样把请求发完。"""
        r = dashboard.TaskRunner()
        r.proc = mock.Mock(pid=999)
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            return mock.Mock(returncode=0)

        with mock.patch.object(task_runner, "IS_WIN", True), \
                mock.patch.object(dashboard.subprocess, "run", fake_run):
            self.assertTrue(r.kill())
        self.assertEqual(seen["cmd"][:3], ["taskkill", "/PID", "999"])
        self.assertIn("/T", seen["cmd"])
        self.assertTrue(r._cancel.is_set())

    def test_only_one_concurrent_start_is_accepted(self):
        runner = dashboard.TaskRunner()
        first_at_reservation = threading.Event()
        release_first = threading.Event()
        second_attempting = threading.Event()
        worker_started = threading.Event()

        def pause_first_start():
            if not first_at_reservation.is_set():
                first_at_reservation.set()
                self.assertTrue(release_first.wait(5))

        def start_second():
            second_attempting.set()
            return runner.start_sequence("second", [])

        with mock.patch.object(runner._cancel, "clear", side_effect=pause_first_start), \
                mock.patch.object(runner, "_run_steps", side_effect=lambda *_: worker_started.set()) as worker, \
                ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(runner.start_sequence, "first", [])
            try:
                self.assertTrue(first_at_reservation.wait(5))
                second = pool.submit(start_second)
                self.assertTrue(second_attempting.wait(5))
                with self.assertRaises(FutureTimeout):
                    second.result(timeout=0.1)
            finally:
                release_first.set()
            self.assertTrue(first.result(timeout=5))
            self.assertFalse(second.result(timeout=5))
            self.assertTrue(worker_started.wait(5))
            worker.assert_called_once()

    def test_stop_during_popen_terminates_before_reading_stdout(self):
        runner = dashboard.TaskRunner()
        spawning = threading.Event()
        allow_registration = threading.Event()
        terminated = threading.Event()
        finished = threading.Event()
        proc = mock.Mock()
        parser = mock.Mock()

        def spawn(*args, **kwargs):
            spawning.set()
            if not allow_registration.wait(5):
                raise TimeoutError("test did not release Popen")
            return proc

        def read_stdout():
            self.assertTrue(terminated.is_set())
            return next(output)

        output = iter([b"partial\n", b""])
        proc.stdout.readline.side_effect = read_stdout
        proc.wait.return_value = 0
        with mock.patch.object(task_runner, "popen_task", side_effect=spawn) as popen, \
                mock.patch.object(task_runner, "terminate", side_effect=lambda *a, **kw: terminated.set()) as stop, \
                mock.patch.object(task_runner, "append_run", side_effect=lambda *a: finished.set()) as append, \
                mock.patch.object(dashboard, "RUNNER", runner):
            self.assertTrue(runner.start_sequence("blocked", [(["first"], (parser, "key")), (["next"], None)]))
            try:
                self.assertTrue(spawning.wait(5))
                self.assertEqual(dashboard._act_stop({}, []), {"ok": True, "msg": "已请求停止「blocked」"})
                stop.assert_not_called()
            finally:
                allow_registration.set()
            self.assertTrue(finished.wait(5))
            self.assertTrue(terminated.is_set())
            stop.assert_called_once_with(proc, windows=task_runner.IS_WIN, process_group=True)
            popen.assert_called_once()
            parser.assert_not_called()
            self.assertFalse(append.call_args.args[2])
            self.assertNotIn("[异常]", "\n".join(row["line"] for row in runner.logs_since(0)))

    def test_step_timeout_stops_silent_process_and_skips_next_step(self):
        with mock.patch.dict(os.environ, {"CMCC_TASK_STEP_TIMEOUT_SECONDS": "0.05"}):
            runner = dashboard.TaskRunner()
        terminated = threading.Event()
        finished = threading.Event()
        proc = mock.Mock()

        def read_stdout():
            if not terminated.wait(5):
                raise TimeoutError("step did not stop while stdout was idle")
            return b""

        proc.stdout.readline.side_effect = read_stdout
        proc.wait.return_value = 0
        with mock.patch.object(task_runner, "popen_task", return_value=proc) as popen, \
                mock.patch.object(task_runner, "terminate", side_effect=lambda *a, **kw: terminated.set()) as stop, \
                mock.patch.object(task_runner, "append_run", side_effect=lambda *a: finished.set()) as append:
            self.assertTrue(runner.start_sequence("timeout", [(["first"], None), (["next"], None)]))
            self.assertTrue(finished.wait(6))
            stop.assert_called_once_with(proc, windows=task_runner.IS_WIN, process_group=True)
            popen.assert_called_once()
            self.assertIn("[超时] 当前步骤已运行 0.05 秒", "\n".join(row["line"] for row in runner.logs_since(0)))
            self.assertFalse(append.call_args.args[2])

    def test_timer_from_previous_step_cannot_stop_next_step(self):
        runner = dashboard.TaskRunner()
        first = mock.Mock()
        second = mock.Mock()
        first.stdout.readline.return_value = b""
        first.wait.return_value = second.wait.return_value = 0

        def read_second_step():
            _, callback = timer.call_args_list[0].args
            callback(*timer.call_args_list[0].kwargs["args"])
            return b""

        second.stdout.readline.side_effect = read_second_step
        with mock.patch.object(task_runner, "popen_task", side_effect=[first, second]), \
                mock.patch.object(task_runner.threading, "Timer") as timer, \
                mock.patch.object(task_runner, "terminate") as stop, \
                mock.patch.object(task_runner, "append_run") as append:
            runner._run_steps([(["first"], None), (["second"], None)], shell=False)
        self.assertEqual(timer.call_count, 2)
        self.assertEqual(timer.return_value.cancel.call_count, 2)
        stop.assert_not_called()
        self.assertTrue(append.call_args.args[2])

    def test_timeout_after_output_finished_does_not_fail_step(self):
        """输出已读完、正在回收时定时器才抢到锁：不得把成功步骤记成超时失败。"""
        runner = dashboard.TaskRunner()
        proc = mock.Mock(returncode=None)
        proc.stdout.readline.return_value = b""

        def late_timer_then_exit():
            _, callback = timer.call_args.args
            callback(*timer.call_args.kwargs["args"])
            return 0

        proc.wait.side_effect = late_timer_then_exit
        with mock.patch.object(task_runner, "popen_task", return_value=proc),                 mock.patch.object(task_runner.threading, "Timer") as timer,                 mock.patch.object(task_runner, "terminate") as stop,                 mock.patch.object(task_runner, "append_run") as append:
            runner._run_steps([(["only"], None)], shell=False)
        stop.assert_not_called()
        self.assertFalse(runner._cancel.is_set())
        self.assertTrue(append.call_args.args[2])

    def test_stop_terminates_outside_state_lock(self):
        """终止可能耗时数秒，期间状态锁必须可用（否则任务槽被卡死）。"""
        runner = dashboard.TaskRunner()
        runner.running = True
        runner.label = "x"
        runner.proc = mock.Mock(returncode=None)
        lock_free = []

        def fake_terminate(*a, **kw):
            got = runner._state_lock.acquire(blocking=False)
            lock_free.append(got)
            if got:
                runner._state_lock.release()

        with mock.patch.object(task_runner, "terminate", side_effect=fake_terminate):
            self.assertEqual(runner.request_stop(), "x")
        self.assertEqual(lock_free, [True])

    def test_stop_skips_already_reaped_process(self):
        runner = dashboard.TaskRunner()
        runner.running = True
        runner.proc = mock.Mock(returncode=0)        # 已回收：PID 可能已被复用
        with mock.patch.object(task_runner, "terminate") as stop:
            runner.request_stop()
        stop.assert_not_called()

    def test_step_timeout_zero_disables_limit(self):
        with mock.patch.dict(os.environ, {"CMCC_TASK_STEP_TIMEOUT_SECONDS": "0"}):
            runner = dashboard.TaskRunner()
        self.assertIsNone(runner._step_timeout(["python", "cmcc_sign.py"]))
        self.assertEqual(dashboard.TaskRunner.DEFAULT_STEP_TIMEOUT, 6 * 3600)

    def test_step_timeout_keeps_scheduled_seckill_waits(self):
        with mock.patch.dict(os.environ, {"CMCC_TASK_STEP_TIMEOUT_SECONDS": "123"}):
            runner = dashboard.TaskRunner()
        for frozen in (False, True):
            with self.subTest(frozen=frozen), mock.patch.object(sys, "frozen", frozen, create=True):
                self.assertIsNone(runner._step_timeout(dashboard.py("cmcc_seckill.py", "--at", "11:59:50")))
                self.assertIsNone(runner._step_timeout(dashboard.py("run_all.py", "--seckill")))
                self.assertEqual(runner._step_timeout(dashboard.py("cmcc_seckill.py", "--once")), 123)
                self.assertEqual(runner._step_timeout(dashboard.py("run_all.py", "--seckill", "--dry-run")), 123)

    def test_console_log_survives_restart(self):
        """跑了十几次后重开控制台，「日志」页不该是一块空白。"""
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "console.log"
            r1 = dashboard.TaskRunner(path)
            r1.push("▶ 签到")
            r1.push("✓ 今日已签\n")
            r2 = dashboard.TaskRunner(path)
            self.assertEqual([l["line"] for l in r2.logs], ["▶ 签到", "✓ 今日已签"])
            self.assertEqual(r2.seq, 2, "seq 要接着往上数，前端靠它增量拉取")

    def test_console_log_read_keeps_undecodable_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "console.log"
            path.write_bytes(b"\xff\xfe")
            runner = dashboard.TaskRunner(path)
            self.assertEqual(runner.logs_since(0), [])
            self.assertEqual(path.read_bytes(), b"\xff\xfe")

    def test_console_log_truncate_keeps_replayed_rows_on_write_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "console.log"
            path.write_text('{"t":"1","line":"saved"}\n', encoding="utf-8")
            err = OSError("write denied")
            with mock.patch.object(Path, "write_text", side_effect=err), \
                    mock.patch.object(task_runner, "_swallow") as swallow:
                runner = dashboard.TaskRunner(path)
            self.assertEqual(runner.logs_since(0), [{"seq": 1, "t": "1", "line": "saved"}])
            swallow.assert_called_once_with("log.truncate", err)

    def test_console_log_trimmed_on_start(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "console.log"
            path.write_text("".join(json.dumps({"t": "x", "line": str(i)}) + "\n"
                                    for i in range(dashboard.TaskRunner.LOG_KEEP + 50))
                            + "坏行\n", encoding="utf-8")
            r = dashboard.TaskRunner(path)
            self.assertEqual(len(r.logs), dashboard.TaskRunner.LOG_KEEP - 1)
            self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()),
                             dashboard.TaskRunner.LOG_KEEP - 1)

    def test_cancelled_sequence_skips_remaining_steps(self):
        """「刷新状态」是顺序多步：杀掉当前一步后不能接着跑下一个账号。"""
        r = dashboard.TaskRunner()
        r._cancel.set()
        seen = []
        with mock.patch.object(r, "_run_one", lambda cmd, shell: seen.append(cmd) or 0), \
                mock.patch.object(task_runner, "append_run", lambda *a, **k: None):
            r._run_steps([(["a"], None), (["b"], None)], shell=False)
        self.assertEqual(seen, [])
        self.assertFalse(r.running)
        self.assertTrue(any("已停止" in l["line"] for l in r.logs))

    def test_refresh_status_without_accounts_explains_next_step(self):
        with mock.patch.object(dashboard, "scan_accounts", lambda: []), \
                mock.patch.object(dashboard, "RUNNER", mock.Mock(running=False)):
            r = dashboard.do_action({"action": "refresh_status"})
        self.assertFalse(r["ok"])
        self.assertIn("新建账号", r["err"])

    def test_refresh_status_skips_expired_accounts(self):
        accts = [
            {"key": "dead1", "plat": "qwhdhub", "file": "configs/dead1.json", "token_state": "filled"},
            {"key": "dead2", "plat": "BASS", "file": "configs_fj/dead2.json", "token_state": "filled"},
            {"key": "live", "plat": "qwhdhub", "file": "configs/live.json", "token_state": "filled"},
        ]
        stats = {dashboard.stats_key("BASS", "dead2"): {"token_bass": "expired"}}
        runner = mock.Mock(running=False)
        runner.start_sequence.return_value = True
        with mock.patch.object(dashboard, "scan_accounts", lambda: accts), \
                mock.patch.object(dashboard, "preflight", lambda: (True, "")), \
                mock.patch.object(dashboard, "load_stats", lambda: stats), \
                mock.patch.object(dashboard, "known_dead",
                                  lambda p: Path(p).name == "dead1.json"), \
                mock.patch.object(dashboard, "RUNNER", runner):
            r = dashboard.act_refresh_status()
        self.assertTrue(r["ok"])
        steps = runner.start_sequence.call_args[0][1]
        self.assertEqual(len(steps), 1)
        self.assertIn("configs/live.json", " ".join(steps[0][0]).replace("\\", "/"))

    def test_sched_cn_covers_all_sched_defs(self):
        for kind in dashboard.SCHED_DEF:
            self.assertIn(kind, dashboard.SCHED_CN)
        self.assertEqual(dashboard.SCHED_CN["morning"], "晨间一站式")

    def test_frontend_has_no_stale_1145_1154_hints(self):
        for rel in ("static/js/dash.js", "static/index.html"):
            txt = (dashboard.BASE / rel).read_text(encoding="utf-8")
            self.assertNotIn("11:45", txt, rel)
            self.assertNotIn("11:54", txt, rel)

    # ---- 首屏不被 PowerShell 卡住 ----

    def test_cold_sched_read_does_not_block_first_paint(self):
        calls = []

        def slow_run(*a, **k):
            calls.append(1)
            time.sleep(0.3)
            return mock.Mock(stdout=b"[]")

        with mock.patch.object(dashboard, "IS_WIN", True), \
                mock.patch.object(dashboard.subprocess, "run", slow_run):
            t0 = time.time()
            out = dashboard._sched_state(ttl=90)
            elapsed = time.time() - t0
            dashboard._sched_wait()
        self.assertLess(elapsed, 0.2, "冷启动读取不能挡首屏")
        self.assertEqual(out, [])
        self.assertEqual(len(calls), 1)

    def test_sched_read_failure_is_distinguishable_from_none_registered(self):
        with mock.patch.object(dashboard, "IS_WIN", True), \
                mock.patch.object(dashboard.subprocess, "run", side_effect=OSError("blocked")):
            dashboard._sched_state(ttl=0)
        self.assertIs(dashboard._SCHED_CACHE["ok"], False)

    # ---- 计划任务日志 / 账号管理 ----

    def test_tasklog_whitelist_and_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs = Path(tmp) / "logs"
            logs.mkdir()
            (logs / "daily_reward.log").write_text("\n".join("行%d" % i for i in range(50)), encoding="utf-8")
            with mock.patch.object(dashboard, "BASE", Path(tmp)):
                self.assertIsNone(dashboard.read_task_log("../config.json"))
                self.assertIsNone(dashboard.read_task_log("not-a-task.log"))
                self.assertIsNone(dashboard.read_task_log("keepalive.log"))  # 已精简，不再白名单内
                r = dashboard.read_task_log("daily_reward.log", tail=5)
        self.assertEqual(len(r["lines"]), 5)
        self.assertEqual(r["lines"][-1], "行49")

    def test_tasklog_and_favicon_routes(self):
        self.assertEqual(_dashboard_status("/api/tasklog?name=../config.json"), 404)
        self.assertIn(_dashboard_status("/favicon.ico"), (200, 204))

    def test_account_new_and_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(dashboard, "BASE", Path(tmp)):
                r = dashboard.do_action({"action": "account_new", "plat": "BASS", "phone": "13800001234"})
                self.assertTrue(r["ok"], r)
                f = Path(tmp) / "configs_fj" / "1234.json"
                self.assertTrue(f.is_file())
                self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["phone"], "13800001234")
                self.assertFalse(dashboard.do_action(
                    {"action": "account_new", "plat": "BASS", "phone": "123"})["ok"])
                self.assertFalse(dashboard.do_action(
                    {"action": "account_new", "plat": "BASS", "name": "..\\evil"})["ok"])
                self.assertFalse(dashboard.do_action(
                    {"action": "account_save", "file": "../config.json", "phone": "13800001234"})["ok"])
                r2 = dashboard.do_action({"action": "account_save", "file": "configs_fj/1234.json",
                                          "bark_url": "https://api.day.app/x",
                                          "serverchan_sendkey": "ABC123"})
                self.assertTrue(r2["ok"], r2)
                cfg = json.loads(f.read_text(encoding="utf-8"))
                self.assertEqual(cfg["bark_url"], "https://api.day.app/x")
                self.assertFalse(dashboard.do_action(
                    {"action": "account_save", "file": "configs_fj/1234.json",
                     "serverchan_sendkey": "a;b"})["ok"])
                self.assertFalse(dashboard.do_action(
                    {"action": "account_save", "file": "configs_fj/1234.json",
                     "bark_url": "javascript:alert(1)"})["ok"])

    def test_scan_accounts_reports_notify_without_leaking_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "configs_fj"
            d.mkdir()
            (d / "1234.json").write_text(json.dumps({
                "phone": "13800001234", "bearer_token": "x",
                "bark_url": "https://api.day.app/secret", "serverchan_sendkey": "SECRET"}),
                encoding="utf-8")
            with mock.patch.object(dashboard, "BASE", Path(tmp)):
                a = dashboard.scan_accounts()[0]
        self.assertTrue(a["has_bark"])
        self.assertTrue(a["has_sendkey"])
        self.assertNotIn("secret", json.dumps(a))
        self.assertNotIn("SECRET", json.dumps(a))

    def test_har_import_creates_missing_bass_config(self):
        """全新安装：号码已知但 configs_fj 为空时必须自动建配置，而不是让人手工复制模板。"""
        har = {"log": {"entries": [
            {"startedDateTime": "2026-11-20T04:00:00Z",
             "request": {"url": "https://wx.10086.cn/qwhdsso/appTokenLogin", "headers": [],
                         "postData": {"text": json.dumps({
                             "token": "JSESSIONID=A; UID=1; ticketID=x",
                             "userCheckId": format(13800001234, "X")})}}},
            {"startedDateTime": "2026-11-20T04:00:01Z",
             "request": {"url": "https://wap.fj.10086.cn/bass-cultivateGameServer/sign/getSignInfo",
                         "headers": [{"name": "Authorization",
                                      "value": "Bearer 12345678-1234-1234-1234-123456789abc"}]}}]}}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(har_import, "BASE", Path(tmp)), \
                    mock.patch.object(har_import, "_verify_national"), \
                    mock.patch.object(har_import, "_verify_bass"), \
                    mock.patch.object(har_import, "_masked_phone_of_bearer", return_value="138****1234"):
                rep = har_import.apply(json.dumps(har))
            f = Path(tmp) / "configs_fj" / "1234.json"
            self.assertTrue(f.is_file(), rep)
            cfg = json.loads(f.read_text(encoding="utf-8"))
            self.assertEqual(cfg["phone"], "13800001234")
            self.assertTrue(cfg["bearer_token"].startswith("12345678"))
            self.assertTrue(any("已新建" in l for l in rep), rep)

    def test_har_import_unknown_owner_gives_actionable_hint(self):
        har = {"log": {"entries": [
            {"startedDateTime": "2026-11-20T04:00:01Z",
             "request": {"url": "https://wap.fj.10086.cn/bass-cultivateGameServer/sign/getSignInfo",
                         "headers": [{"name": "Authorization",
                                      "value": "Bearer 12345678-1234-1234-1234-123456789abc"}]}}]}}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(har_import, "BASE", Path(tmp)), \
                    mock.patch.object(har_import, "_masked_phone_of_bearer", return_value=""):
                rep = har_import.apply(json.dumps(har))
        line = next(l for l in rep if l.startswith("✗ BASS"))
        self.assertIn("新建账号", line)
        self.assertNotIn("请在页面上选择账号后再导入", line)


# ======================================================================
# 喂到饲料用完：不用每次手填轮数
# ======================================================================

class TestFeedAll(unittest.TestCase):
    def _call(self, fodder, calls, batch_code="0000", stage_prog=0):
        """模拟真实投喂：batch 扣 250、single 扣 50，饲料不足 50 即停。"""
        st = {"fodder": fodder}

        def ok(code):
            return str(code) in ("0", "0000")

        def fake_call(s, cfg, ep, **kw):
            calls.append(ep)
            if ep == "index_info":
                return {"ok": True, "data": {"fodderSurplus": st["fodder"]}}
            if ep == "stage_info":
                return {"ok": True, "data": {"feedFodders": stage_prog,
                                             "stageInfo": {"feedNeedFodderCount": 5000,
                                                           "stageName": "一阶"}}}
            if ep == "batch_feed":
                if ok(batch_code):
                    st["fodder"] -= 250
                return {"ok": ok(batch_code), "code": batch_code, "msg": "模拟", "data": {}}
            if ep == "single_feed":
                st["fodder"] -= 50
                return {"ok": True, "code": "0000", "data": {}}
            return {"ok": True, "code": "0", "data": {}}
        return fake_call

    def _run_feed(self, fodder, **kw):
        import cmcc_fj as FJ
        calls = []
        args = types.SimpleNamespace(feed=0, feed_all=True,
                                     auto_claim=True, continue_stage=False)
        res = {"feeds": 0}
        with mock.patch.object(FJ, "call", self._call(fodder, calls, **kw)), \
                mock.patch.object(FJ, "pause", lambda *a, **k: None), \
                redirect_stdout(io.StringIO()):
            n = FJ.run_feed(None, {}, args, res, "fee", "k", lambda *a, **k: None)
        return n, calls

    def test_rounds_computed_from_fodder(self):
        n, calls = self._run_feed(1000)
        self.assertEqual(n, 4, "1000 饲料应喂 4 轮 batchFeed（每轮 250）")
        self.assertEqual(calls.count("batch_feed"), 4)
        self.assertEqual(calls.count("single_feed"), 0)

    def test_leftover_below_250_uses_single_feed(self):
        n, calls = self._run_feed(1249)
        self.assertEqual(n, 8, "1249 = 4×250 + 4×50 + 49，尾料应改用单次 feed")
        self.assertEqual(calls.count("batch_feed"), 4)
        self.assertEqual(calls.count("single_feed"), 4)

    def test_tail_feeds_when_remaining_below_250(self):
        """阶段只剩 200（一阶 4800/5000）时，batchFeed 会回 132，应直接走单次 feed。"""
        n, calls = self._run_feed(200, stage_prog=4800)
        self.assertEqual(n, 4, "剩 200 应喂 4 次单次 feed（50/次）")
        self.assertNotIn("batch_feed", calls)
        self.assertEqual(calls.count("single_feed"), 4)

    def test_no_fodder_means_no_feed(self):
        n, calls = self._run_feed(49)
        self.assertEqual(n, 0)
        self.assertNotIn("batch_feed", calls)
        self.assertNotIn("single_feed", calls)

    def test_code132_falls_back_to_single_feed(self):
        """batchFeed 回 132 时退到单次 feed，不中断整轮。"""
        n, calls = self._run_feed(500, batch_code="132")
        self.assertEqual(n, 10, "500 饲料全部走单次 feed")
        self.assertEqual(calls.count("batch_feed"), 6, "饲料≥250 时才尝试 batch，回 132 后退单次")
        self.assertEqual(calls.count("single_feed"), 10)

    def test_fodder_refreshed_after_feed(self):
        """喂完的余额要复核：stage_info 不带 fodderSurplus，留旧值会误导控制台。"""
        import cmcc_fj as FJ
        state = {"fodder": 500}

        def fake_call(s, cfg, ep, **kw):
            if ep == "index_info":
                return {"ok": True, "data": {"fodderSurplus": state["fodder"]}}
            if ep == "stage_info":
                return {"ok": True, "data": {"feedFodders": 0,
                                             "stageInfo": {"feedNeedFodderCount": 5000,
                                                           "stageName": "一阶"}}}
            if ep == "batch_feed":
                state["fodder"] -= 250
                return {"ok": True, "code": "0000", "data": {}}
            return {"ok": True, "code": "0", "data": {}}

        args = types.SimpleNamespace(feed=0, feed_all=True,
                                     auto_claim=True, continue_stage=False)
        res = {"feeds": 0, "fodder": 500}
        with mock.patch.object(FJ, "call", fake_call), \
                mock.patch.object(FJ, "pause", lambda *a, **k: None), \
                redirect_stdout(io.StringIO()):
            FJ.run_feed(None, {}, args, res, "fee", "k", lambda *a, **k: None)
        self.assertEqual(res["feeds"], 2)
        self.assertEqual(res["fodder"], 0, "喂完余额必须复核，不能留喂前的旧值")

    def test_feed_all_conflicts_with_feed(self):
        import cmcc_fj as FJ
        with mock.patch.object(sys, "argv", ["cmcc_fj.py", "--feed-all", "--feed", "3"]), \
                mock.patch.object(FJ, "load_config", lambda p: {}), \
                redirect_stdout(io.StringIO()):
            rc = FJ.main()
        self.assertEqual(rc, 1)

    def test_policy_save_accepts_feed_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = common.POLICY_FILE
            common.POLICY_FILE = Path(tmp) / "p.json"
            try:
                r = dashboard.do_action({"action": "policy_save",
                                         "bass": {"feed": 0, "feed_all": True}})
                self.assertTrue(r["ok"], r)
                self.assertTrue(r["policy"]["bass"]["feed_all"])
                self.assertEqual(common.load_policy()["bass"]["feed_all"], True)
            finally:
                common.POLICY_FILE = real

    def test_feed_all_defaults_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = common.POLICY_FILE
            common.POLICY_FILE = Path(tmp) / "p.json"
            try:
                self.assertIs(common.load_policy()["bass"]["feed_all"], False)
            finally:
                common.POLICY_FILE = real

    def test_bass_run_passes_feed_all(self):
        cmds = []

        class FakeRunner:
            running = False
            label = ""

            def start(self, label, cmd, parser=None, shell=False):
                cmds.append(cmd)
                return True

        # configs_fj/ 带凭证、不进仓库，CI 上没有真实账号，这里给一个假的
        a = {"key": "fj1", "plat": "BASS", "file": "configs_fj/fj1.json", "phone": "13800001234",
                 "token_state": "filled", "has_bark": False, "has_sendkey": False, "has_pushplus": False}
        real_scan = dashboard.scan_accounts
        dashboard.scan_accounts = lambda: [a]
        self.addCleanup(setattr, dashboard, "scan_accounts", real_scan)
        real = dashboard.RUNNER
        dashboard.RUNNER = FakeRunner()
        try:
            dashboard.do_action({"action": "bass_run", "key": a["key"], "feed_all": 1})
        finally:
            dashboard.RUNNER = real
        self.assertIn("--feed-all", cmds[-1])
        self.assertNotIn("--feed", cmds[-1])


# ======================================================================
# 喂养累计（昨日投喂奖励）：先看见，别再静默漏领
# ======================================================================

class TestFeedReward(unittest.TestCase):
    def _state(self, payload):
        import cmcc_fj as FJ
        with mock.patch.object(FJ, "call",
                               lambda s, c, k, **kw: {"ok": True, "code": "0000", "data": payload}):
            return FJ.feed_reward_state(None, {})

    def test_completed_is_claimable(self):
        fr, checked = self._state({"taskStatus": "COMPLETED", "fodder": 950, "recordId": 1,
                                  "expireTime": "2999-01-01 00:00:00"})
        self.assertTrue(checked)
        self.assertEqual(fr["fodder"], 950)
        self.assertEqual(fr["record_id"], "1")

    def test_received_is_none(self):
        self.assertEqual(self._state({"taskStatus": "RECEIVED", "fodder": 950}), (None, True))

    def test_expired_is_none(self):
        self.assertEqual(self._state({"taskStatus": "COMPLETED",
                                      "expireTime": "2020-01-01 00:00:00"}), (None, True))

    def test_no_reward_and_network_failure_are_distinct(self):
        import cmcc_fj as FJ
        with mock.patch.object(FJ, "call", side_effect=[
            {"ok": False, "code": "1503", "data": None},
            {"ok": False, "code": 1600, "msg": "前置任务未完成", "data": None},
            {"ok": False, "code": -1, "data": None},
        ]):
            self.assertEqual(FJ.feed_reward_state(None, {}), (None, True))
            self.assertEqual(FJ.feed_reward_state(None, {}), (None, True))
            self.assertEqual(FJ.feed_reward_state(None, {}), (None, False))

    def test_success_without_reward_object_is_checked(self):
        for data in (None, [], ""):
            with self.subTest(data=data):
                self.assertEqual(self._state(data), (None, True))

    def test_query_failure_keeps_state_and_logs_response(self):
        failure = {"ok": False, "code": -1, "msg": "查询超时"}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(cmcc_fj, "BASE", Path(tmp)), \
                mock.patch.object(cmcc_fj, "call", return_value=failure), \
                mock.patch.object(cmcc_fj, "track_daily") as track:
            cmcc_fj.handle_feed_reward(None, {}, "test", {}, dry_run=False)
        self.assertIn("暂时无法确认", out.getvalue())
        self.assertIn("code=-1 msg=查询超时", out.getvalue())
        track.assert_not_called()

    def test_claim_dry_run_and_timeout_keep_pending_until_success(self):
        import cmcc_fj as FJ
        pending = {"ok": True, "code": "0000", "data": {
            "taskStatus": "COMPLETED", "fodder": 750, "expireTime": "2999-01-01 00:00:00"}}
        failure = {"ok": False, "code": -1, "msg": "超时", "data": None}
        success = {"ok": True, "code": "0000", "data": None}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            path = Path(tmp) / "gui_data" / "daily_state.json"
            with mock.patch.object(FJ, "BASE", Path(tmp)), \
                 mock.patch.object(FJ, "call", side_effect=[
                    pending, pending, failure, pending, success,
                 ]) as call:
                res = {}
                FJ.handle_feed_reward(None, {}, "test", res, dry_run=True)
                self.assertEqual(res["feed_reward"]["fodder"], 750)
                call.assert_called_once_with(None, {}, "next_receive")

                res = {}
                FJ.handle_feed_reward(None, {}, "test", res, dry_run=False)
                self.assertEqual(res["feed_reward"]["fodder"], 750)
                self.assertNotIn("feed_reward_received", res)
                self.assertEqual(call.call_count, 3)
                call.assert_called_with(None, {}, "feed_reward_claim", retries=0)

                res = {}
                FJ.handle_feed_reward(None, {}, "test", res, dry_run=False)
                self.assertEqual(res["feed_reward_received"], 750)
                self.assertIsNone(res["feed_reward"])
                self.assertIsNone(common.load_json(path)["test"]["feed_reward"])

    def test_checked_observation_clears_stale_reminder(self):
        import cmcc_fj as FJ
        acc = {"feed_reward": {"fodder": 950}}
        FJ._apply_daily(acc, None, None, None, datetime(2026, 11, 20, 20, 0), None, True)
        self.assertIsNone(acc["feed_reward"], "已领/已过期要清掉旧提醒")
        FJ._apply_daily(acc, None, None, None, datetime(2026, 11, 20, 20, 0), {"fodder": 950}, True)
        self.assertEqual(acc["feed_reward"]["fodder"], 950)

    def test_unchecked_keeps_previous(self):
        import cmcc_fj as FJ
        acc = {"feed_reward": {"fodder": 950}}
        FJ._apply_daily(acc, None, None, None, datetime(2026, 11, 20, 20, 0))
        self.assertEqual(acc["feed_reward"]["fodder"], 950)


class TestFeedMeet(unittest.TestCase):
    """喂养轮次链：COMPLETED 轮次 doMeet 领奖+解锁，老号不误碰。"""

    def _meet(self, tasks):
        return {"ok": True, "code": "0000", "data": {"taskDtoList": tasks}}

    def test_completed_current_round_is_claimable(self):
        import cmcc_fj as FJ
        tasks = [{"id": 11, "taskName": "第二轮", "taskStatus": "COMPLETED",
                  "currentTask": True, "fodder": 550,
                  "expireTime": "2999-01-01 00:00:00"},
                 {"id": 12, "taskName": "第三轮", "taskStatus": "LOCK",
                  "currentTask": False, "fodder": 700, "expireTime": ""}]
        with mock.patch.object(FJ, "call", return_value=self._meet(tasks)):
            pending, checked, _ = FJ.meet_state(None, {})
        self.assertTrue(checked)
        self.assertEqual(pending["fodder"], 550)
        self.assertEqual(pending["name"], "第二轮")

    def test_non_current_and_expired_not_claimable(self):
        import cmcc_fj as FJ
        tasks = [{"id": 10, "taskName": "第一轮", "taskStatus": "COMPLETED",
                  "currentTask": False, "fodder": 450,
                  "expireTime": "2999-01-01 00:00:00"}]
        with mock.patch.object(FJ, "call", return_value=self._meet(tasks)):
            self.assertEqual(FJ.meet_state(None, {})[:2], (None, True))
        expired = [{"id": 11, "taskName": "第二轮", "taskStatus": "COMPLETED",
                    "currentTask": True, "fodder": 550,
                    "expireTime": "2020-01-01 00:00:00"}]
        with mock.patch.object(FJ, "call", return_value=self._meet(expired)):
            self.assertEqual(FJ.meet_state(None, {})[:2], (None, True))

    def test_non_new_account_1606_is_not_claimed(self):
        import cmcc_fj as FJ
        with mock.patch.object(FJ, "call", return_value={
                "ok": False, "code": "1606", "msg": "非新人", "data": None}):
            self.assertEqual(FJ.meet_state(None, {})[:2], (None, True))

    def test_handle_meet_claims_and_records(self):
        import cmcc_fj as FJ
        tasks = [{"id": 11, "taskName": "第二轮", "taskStatus": "COMPLETED",
                  "currentTask": True, "fodder": 550,
                  "expireTime": "2999-01-01 00:00:00"}]
        success = {"ok": True, "code": "0000", "data": {"taskName": "第三轮"}}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            with mock.patch.object(FJ, "BASE", Path(tmp)), \
                 mock.patch.object(FJ, "pause", lambda *a, **k: None), \
                 mock.patch.object(FJ, "call", side_effect=[self._meet(tasks), success]) as call:
                res = {}
                FJ.handle_meet(None, {}, "test", res, dry_run=False)
                self.assertEqual(res["meet_received"], 550)
                self.assertEqual(res["meet_round"], "第二轮")
                self.assertEqual(call.call_args_list[-1].args[2], "do_meet")

    def test_handle_meet_dry_run_does_not_claim(self):
        import cmcc_fj as FJ
        tasks = [{"id": 11, "taskName": "第二轮", "taskStatus": "COMPLETED",
                  "currentTask": True, "fodder": 550,
                  "expireTime": "2999-01-01 00:00:00"}]
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            with mock.patch.object(FJ, "BASE", Path(tmp)), \
                 mock.patch.object(FJ, "call", return_value=self._meet(tasks)) as call:
                res = {}
                FJ.handle_meet(None, {}, "test", res, dry_run=True)
                self.assertNotIn("meet_received", res)
                call.assert_called_once()  # 只查状态，未调 do_meet


class TestVisitTaskWhitelist(unittest.TestCase):
    """任务白名单：DO 空报完成，真充值/真开推送不代做。"""

    TASKS = [
        {"id": 21, "taskName": "查看套餐详情", "taskStatus": "UN_DO", "completeType": "VISIT"},
        {"id": 27, "taskName": "领取全球通礼包", "taskStatus": "UN_DO", "completeType": "DO"},
        {"id": 25, "taskName": "领取活跃礼包", "taskStatus": "UN_DO", "completeType": "DO"},
        {"id": 20, "taskName": "当月充值任意金额", "taskStatus": "UN_DO", "completeType": "APP_RECHARGE"},
        {"id": 19, "taskName": "开启APP消息推送", "taskStatus": "UN_DO", "completeType": "APP_NOTICE"},
        {"id": 24, "taskName": "APP首页访问活动", "taskStatus": "RECEIVED", "completeType": "APP_VISIT"},
    ]

    def _run(self):
        import cmcc_fj as FJ
        posted = []
        res = {"tasks": 0, "token": "ok"}

        def fake_call(s, cfg, ep, **kw):
            if ep == "task_list":
                return {"ok": True, "code": "0000", "data": self.TASKS}
            return {"ok": True, "code": "0", "data": {}}

        def fake_post(s, cfg, path, **kw):
            posted.append(path)
            return {"ok": True, "code": "0000", "data": {}}

        with mock.patch.object(FJ, "call", fake_call), \
                mock.patch.object(FJ, "call_post", fake_post), \
                mock.patch.object(FJ, "pause", lambda *a, **k: None), \
                redirect_stdout(io.StringIO()):
            ok = FJ.run_visit_tasks(None, {}, res)
        return ok, posted, res

    def test_do_tasks_are_reported(self):
        ok, posted, res = self._run()
        self.assertTrue(ok)
        self.assertTrue(any(p.endswith("/task/doTask/27") for p in posted))
        self.assertTrue(any(p.endswith("/task/doTask/25") for p in posted))
        self.assertTrue(any(p.endswith("/task/doTask/21") for p in posted))

    def test_recharge_and_notice_are_skipped(self):
        ok, posted, res = self._run()
        self.assertFalse(any(p.endswith("/task/doTask/20") for p in posted),
                         "真充值不能代做")
        self.assertFalse(any(p.endswith("/task/doTask/19") for p in posted),
                         "真开推送不能代做")
        self.assertEqual(res["tasks"], 3)


class TestRotatingLogArchive(unittest.TestCase):
    """跨天归档：旧文件要归到它自己那天的名字，今天的输出另起新文件。

    早先只改了 target 的路径、没有真的改名，于是当天的全部输出被写进
    「daily_reward.2026-11-20.log」（昨天日期）这种文件里，
    而 daily_reward.log 停在昨天不动——按日期翻日志会看错。
    """

    def test_each_day_lands_in_its_own_file(self):
        import datetime
        import run_all

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.log"
            # 先造一个「两天前写的内容」，并把修改时间设成那天
            old_day = datetime.date.today() - datetime.timedelta(days=2)
            path.write_text("旧内容\n", encoding="utf-8")
            t = datetime.datetime.combine(old_day, datetime.time(12, 0)).timestamp()
            os.utime(path, (t, t))

            lg = run_all.RotatingLog(path)
            lg.line("今天的内容")

            arch = path.with_name(f"x.{old_day.isoformat()}.log")
            self.assertTrue(arch.is_file(), "前几天的归档文件没生成")
            self.assertIn("旧内容", arch.read_text(encoding="utf-8"))
            self.assertNotIn("今天的内容", arch.read_text(encoding="utf-8"))
            live = path.read_text(encoding="utf-8")
            self.assertIn("今天的内容", live)
            self.assertNotIn("旧内容", live)


class TestXunbaoTaskReport(unittest.TestCase):
    """寻宝的「加骰子任务」不能随便报。

    task/report 只递 taskCode，服务端不校验是否真做过：一律上报等于白拿骰子，
    而这个号一旦被活动方标记异常，整个寻宝都玩不了。
    「参与一起消消乐 / 参与大转盘」这两类只有在**这一轮真跑过**时才允许报。
    """

    def test_assist_never_reported(self):
        import cmcc_xunbao as X
        t = {"taskCode": "TASK_1501", "taskName": "好友助力（每日最多3次）"}
        self.assertFalse(X.task_reportable(t))
        self.assertFalse(X.task_reportable(t, True, True))

    def test_notify_task_reported_after_har_probe(self):
        """2026-11-29 抓包证实 TASK_1502 点一下 task/report 就 +5 骰子，
        无前置接口、periodKey=ACTIVITY 一次性，服务端允许重复上报。"""
        import cmcc_xunbao as X
        t = {"taskCode": "TASK_1502", "taskName": "打开消息提醒"}
        self.assertTrue(X.task_reportable(t))
        self.assertTrue(X.task_reportable(t, True, True))
        self.assertNotIn("TASK_1502", X.SKIP_TASKS)

    def test_xxl_task_needs_real_run(self):
        import cmcc_xunbao as X
        t = {"taskCode": "TASK_1515", "taskName": "参与一起消消乐活动"}
        self.assertFalse(X.task_reportable(t))
        self.assertFalse(X.task_reportable(t, did_luck=True))
        self.assertTrue(X.task_reportable(t, did_xxl=True))

    def test_luck_task_needs_real_roll(self):
        import cmcc_xunbao as X
        t = {"taskCode": "TASK_9999", "taskName": "参与天天大转盘"}
        self.assertFalse(X.task_reportable(t))
        self.assertFalse(X.task_reportable(t, did_xxl=True))
        self.assertTrue(X.task_reportable(t, did_luck=True))

    def test_plain_browse_task_still_reported(self):
        import cmcc_xunbao as X
        t = {"taskCode": "TASK_1509", "taskName": "浏览活动页"}
        self.assertTrue(X.task_reportable(t))

    def test_bass_button_carries_xunbao(self):
        """「只跑福建活动」必须带寻宝；只跑全国签到不能带（福建号才有的活动）。"""
        import dashboard
        captured = []

        def fake_start(label, cmd, **kw):
            captured.append((label, list(cmd)))
            return {"ok": True}

        with mock.patch.object(dashboard, "_start", fake_start):
            dashboard.do_action({"action": "run_all", "platform": "bass"})
            self.assertEqual(len(captured), 1)
            label, cmd = captured[0]
            self.assertIn("--xunbao", cmd)
            self.assertIn("--xunbao-tasks", cmd)
            self.assertIn("含寻宝", label)

            captured.clear()
            dashboard.do_action({"action": "run_all", "platform": "qwhd"})
            label, cmd = captured[0]
            self.assertNotIn("--xunbao", cmd)
            self.assertNotIn("含寻宝", label)

class TestXxlDailyState(unittest.TestCase):
    """11:45 跑消消乐、每小时跑寻宝是两个进程，did_xxl 必须靠当天状态跨进程传递"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.state = self.base / "gui_data" / "xxl_daily_state.json"
        self.real_state = run_all.BASE / "gui_data" / "xxl_daily_state.json"
        patch_base = mock.patch.object(run_all, "BASE", self.base)
        patch_base.start()
        self.addCleanup(patch_base.stop)

    def test_mark_and_query_same_day(self):
        self.assertFalse(run_all.xxl_ran_today())
        run_all.mark_xxl_ran(["fj1", "fj2"])
        self.assertTrue(run_all.xxl_ran_today())
        self.assertTrue(run_all.xxl_ran_today("fj1"))
        self.assertFalse(run_all.xxl_ran_today("9243"))
        # 状态里记全号时，用尾号也能查到（脚本回传名和配置名可能不同）
        run_all.mark_xxl_ran(["13800001234"])
        self.assertTrue(run_all.xxl_ran_today("1234"))

    def test_empty_names_do_not_write(self):
        run_all.mark_xxl_ran([])
        self.assertFalse(self.state.exists())
        run_all.mark_xxl_ran(["fj1"])
        run_all.mark_xxl_ran([])  # 空列表不能清掉已有记录
        self.assertTrue(run_all.xxl_ran_today("fj1"))

    def test_expired_next_day(self):
        run_all.mark_xxl_ran(["fj1"])
        st = json.loads(self.state.read_text(encoding="utf-8"))
        st["date"] = "2000-01-01"
        self.state.write_text(json.dumps(st), encoding="utf-8")
        self.assertFalse(run_all.xxl_ran_today())
        self.assertFalse(run_all.xxl_ran_today("fj1"))

    def _run_xxl(self, dry_run, text="@@XXL_PLAYED 1", ok=True):
        configs = self.base / "configs_fj"
        configs.mkdir(exist_ok=True)
        (configs / "fj1.json").write_text("{}", encoding="utf-8")
        (self.base / "cmcc_xiaoxiaole.py").touch()

        def write_state(path, data, **kwargs):
            self.assertEqual(path, self.state)
            common.atomic_write_json(path, data, **kwargs)

        with mock.patch.object(run_all, "load_policy", return_value={}), \
             mock.patch.object(run_all, "run_script", return_value=("fj1", ok, 0.1, text)), \
             mock.patch.object(run_all, "atomic_write_json", side_effect=write_state), \
             redirect_stdout(io.StringIO()):
            return run_all.run_xxl(dry_run=dry_run, times=1)

    def test_run_xxl_writes_state_under_patched_base(self):
        before = self.real_state.stat() if self.real_state.exists() else None

        self._run_xxl(dry_run=False)

        after = self.real_state.stat() if self.real_state.exists() else None
        self.assertEqual(after, before)
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["accounts"], ["fj1"])

    def test_run_xxl_dry_run_does_not_write_state(self):
        self.assertEqual(self._run_xxl(dry_run=True), [("xxl", "fj1", True, 0.1)])
        self.assertFalse(self.state.exists())

    def test_run_xxl_missing_or_zero_marker_does_not_write_state(self):
        for text in ("", "@@XXL_PLAYED 0"):
            with self.subTest(text=text):
                self._run_xxl(dry_run=False, text=text)
                self.assertFalse(self.state.exists())

    def test_run_xxl_records_completed_round_before_later_failure(self):
        self.assertEqual(self._run_xxl(dry_run=False, ok=False), [("xxl", "fj1", False, 0.1)])
        self.assertTrue(run_all.xxl_ran_today("fj1"))


class TestMailWatchGate(unittest.TestCase):
    """凭证失效标记必须压倒「今天已完成」。

    00:52 那次只跑消消乐/寻宝（--platform none）也写了 today_done，
    结果 01:29 检测到票失效写了 mail_need，mail_watch 却因为「今天已完成」
    一整天不查邮箱——用户 11:40 发来的 HAR 永远导不进去，中午签到和秒杀全空。
    """

    def test_expired_token_always_wakes_watcher(self):
        import mail_watch as MW
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(MW, "BASE", Path(tmp)), \
                mock.patch.object(run_all, "BASE", Path(tmp)):
            run_all.mark_today_done()
            run_all.mark_mail_needed(["a"])
            self.assertTrue(MW.should_check())
            MW.clear_need()
            self.assertFalse(MW.should_check())

    def test_no_need_and_no_done_stays_quiet(self):
        import mail_watch as MW
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(MW, "BASE", Path(tmp)):
            self.assertFalse(MW.should_check())

    def test_partial_run_is_not_today_done(self):
        """--platform none 全成功，也不能算今天做完。"""
        import run_all as R
        self.assertTrue(R.should_mark_done("all", 5, 5))
        self.assertTrue(R.should_mark_done("bass", 3, 3))
        self.assertFalse(R.should_mark_done("none", 4, 4))
        self.assertFalse(R.should_mark_done("all", 4, 5))


class TestDiskImports(unittest.TestCase):
    """打包后必须优先用磁盘上的 .py，而不是 exe 里冻结的旧副本。

    这个坑踩过三次（index.html / common.py / cmcc_xunbao.py），
    修法一直是「在某个函数里单独打补丁」。现在统一成 disk_imports，
    这里守住它的两条边界：非冻结环境完全不介入；只接管项目根目录的顶层模块。
    """

    def test_noop_when_not_frozen(self):
        import disk_imports
        with mock.patch.object(disk_imports, "_installed", None), \
                mock.patch("sys.frozen", False, create=True):
            self.assertIsNone(disk_imports.install())
            self.assertFalse(disk_imports.is_active())

    def test_finder_only_claims_project_modules(self):
        import disk_imports
        from pathlib import Path
        base = Path(__file__).resolve().parent.parent
        f = disk_imports._DiskProjectFinder(base)
        self.assertIn("common", f.names)
        self.assertIn("dashboard", f.names)
        # 标准库 / 第三方包绝不能被接管
        self.assertIsNone(f.find_spec("json"))
        self.assertIsNone(f.find_spec("requests"))
        self.assertIsNone(f.find_spec("common.sub"))     # 子模块交给正常机制

    def test_install_is_idempotent(self):
        import disk_imports
        # install() 会把已导入的项目模块从 sys.modules 里摘掉换成磁盘版。
        # 测试里必须原样还原，否则后面的用例拿到的是另一个 common/dashboard 实例，
        # 表现为「台账写到别处去了」这类莫名其妙的失败（已经踩过一次）。
        before = dict(sys.modules)
        path_before = list(sys.path)
        try:
            with mock.patch("sys.frozen", True, create=True):
                with mock.patch.object(disk_imports, "_installed", None):
                    a = disk_imports.install(Path(__file__).resolve().parent.parent)
                    b = disk_imports.install(Path(__file__).resolve().parent.parent)
                    self.assertIs(a, b)
        finally:
            for name in [n for n in sys.modules if n not in before]:
                del sys.modules[name]
            sys.modules.update(before)
            sys.path[:] = path_before
            # 查找器必须摘掉，否则后续用例 import 到的是「测试装的」那一份
            sys.meta_path[:] = [m for m in sys.meta_path
                                if type(m).__name__ != "_DiskProjectFinder"]
            disk_imports._installed = None


class TestSwallowDiagnostics(unittest.TestCase):
    """静默捕获要留痕，否则排障只能靠猜。"""

    def setUp(self):
        from collections import deque

        import common

        _p = mock.patch.object(common, "SWALLOWED", {}); _p.start(); self.addCleanup(_p.stop)
        _p = mock.patch.object(common, "_SWALLOWED_RECENT", deque(maxlen=50)); _p.start(); self.addCleanup(_p.stop)

    def test_swallow_counts_and_examples(self):
        import common

        common._swallow("log.persist", ValueError("磁盘满"))
        common._swallow("log.persist", ValueError("磁盘满"))
        self.assertEqual(common.SWALLOWED["log.persist"]["count"], 2)
        self.assertEqual(len(common.SWALLOWED["log.persist"]["examples"]), 1)
        self.assertTrue(common.SWALLOWED["log.persist"]["at"])

    def test_swallow_handles_no_exception(self):
        import common

        self.assertIn("webbrowser.open", common._swallow("webbrowser.open"))

    def test_state_exposes_only_recent_swallowed_metadata(self):
        import common
        import dashboard

        for _ in range(50):
            common._swallow("har_import.identity", ValueError("phone=13800138000 token=secret"))
        dashboard._swallow("log.persist", OSError("Authorization: Bearer secret"))

        import tempfile
        from pathlib import Path

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(dashboard, "BASE", Path(tmp)),
            mock.patch.object(dashboard, "_sched_state", return_value=[]),
        ):
            events = dashboard.build_state()["diagnostics"]["swallowed"]
        self.assertEqual(len(events), 50)
        self.assertEqual(events[0]["ctx"], "log.persist")
        self.assertEqual(events[0]["type"], "OSError")
        self.assertEqual(events[-1]["ctx"], "har_import.identity")
        self.assertEqual(events[-1]["type"], "ValueError")
        for event in events:
            self.assertEqual(set(event), {"ctx", "type", "at"})
            self.assertTrue(event["at"])
        events[0]["ctx"] = "mutated"
        self.assertEqual(common.swallowed_diagnostics()[0]["ctx"], "log.persist")


class TestMailNeedUnion(unittest.TestCase):
    """两个号先后失效，标记里的账号列表要取并集，不能后一个覆盖前一个。"""

    def test_accounts_are_merged(self):
        import run_all as R
        import json
        from pathlib import Path
        tmp = Path(self.enterContext_tmp())
        need = tmp / "gui_data" / "mail_need.json"
        with mock.patch.object(R, "BASE", tmp):
            R.mark_mail_needed(["3239"])
            R.mark_mail_needed(["4167"])
            data = json.loads(need.read_text(encoding="utf-8"))
        self.assertTrue(data["needed"])
        self.assertEqual(data["accounts"], ["3239", "4167"])

    def enterContext_tmp(self):
        import tempfile
        d = tempfile.mkdtemp(prefix="cmcc_mailneed_")
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        return d


class TestNoNewSilentCatch(unittest.TestCase):
    """守住「不许再多一处静默失败」。

    项目里有几十处 `except: pass`，都是计划任务探测、可选依赖、窗口回退这类
    确实不该炸的地方，一次性改完风险太大。这里只做一件事：**不许再增加**。
    需要新的静默捕获时，请先问一句「失败了会丢数据吗」，会丢就调 common._swallow。
    修掉一处后，把 BASELINE 调小即可（这一步要人工确认）。
    """

    BASELINE = 1

    def test_no_new_silent_catch(self):
        import re
        from pathlib import Path
        base = Path(__file__).resolve().parent.parent
        hits = []
        for p in sorted(base.glob("*.py")):
            text = p.read_text(encoding="utf-8", errors="replace")
            for m in re.finditer(r"except[^\n]*:\s*\n\s+pass\b", text):
                hits.append(f"{p.name}:{text[:m.start()].count(chr(10)) + 1}")
        self.assertLessEqual(
            len(hits), self.BASELINE,
            "又多了静默吞异常：%s\n（会丢数据的路径请改用 common._swallow，"
            "并去掉这处 pass）" % ", ".join(hits[self.BASELINE:]))


class TestClaimableAwardIds(unittest.TestCase):
    """累计签到门槛奖必须能被扫到——抓包 2026-11-23 实测漏领 21签200MB。"""

    def test_task_award_chance_empty_but_accumulate_ready(self):
        """taskAwardChance 恒为空，已达标未领的奖在 accumulateTaskInfo 里。"""
        status = {
            "taskAwardChance": [],
            "accumulateTaskInfo": [
                {"id": "272891", "num": "3", "lackDay": None, "status": "1"},
                {"id": "272903", "num": "21", "lackDay": None, "status": None,
                 "lotteryText": "抽20元话费券", "lottery": True},
                {"id": "272905", "num": "30", "lackDay": 9, "status": None,
                 "lotteryText": "满签抽50元话费"},
            ],
            "myTaskInfo": [{"id": "302217", "taskType": "continue", "lackDay": 6, "status": None}],
            "fullmarkTask": {"id": "full001", "lackDay": 9, "status": None},
        }
        ids = [tid for tid, _ in cmcc_sign.claimable_award_ids(status)]
        self.assertEqual(ids, ["272903"], "只应领已达标未领的 21 签奖")

    def test_dedup_across_pools(self):
        """同一任务在多个池出现时只领一次，避免重复请求。"""
        task = {"id": "272903", "lackDay": None, "status": None}
        status = {"taskAwardChance": [dict(task)],
                  "accumulateTaskInfo": [dict(task)],
                  "myTaskInfo": [dict(task)]}
        self.assertEqual(len(cmcc_sign.claimable_award_ids(status)), 1)

    def test_success_records_award(self):
        """真领到（code=SUCCESS 且返回 prizeName）才写台账，失败不写。"""
        status = {"accumulateTaskInfo": [
            {"id": "272903", "lackDay": None, "status": None, "lotteryText": "抽20元话费券"}]}
        resp = {"code": "SUCCESS", "msg": "成功",
                "data": {"prizeName": "21签200MB日包"}}

        class FakeResp:
            def json(self):
                return resp

        s = mock.Mock()
        s.post.return_value = FakeResp()
        tmp = tempfile.mkdtemp(prefix="cmcc_claim_")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        awards = Path(tmp) / "awards.json"
        with mock.patch.object(common, "AWARDS_FILE", awards), \
             mock.patch.object(cmcc_sign, "record_award",
                               side_effect=lambda *a, **k: common.record_award(*a, **k)), \
             mock.patch.object(cmcc_sign.time, "sleep"):
            lines = cmcc_sign.claim_task_awards(s, "https://wx.10086.cn/", status,
                                                account="13800001234")
        self.assertTrue(any("21签200MB日包" in line for line in lines))
        recs = json.loads(awards.read_text(encoding="utf-8"))["records"]
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["name"], "21签200MB日包")
        self.assertEqual(recs[0]["source"], "累计签到")

    def test_failed_claim_not_recorded(self):
        """重复领取返回「任务状态异常」时不写台账。"""
        status = {"accumulateTaskInfo": [
            {"id": "272903", "lackDay": None, "status": "1"}]}
        self.assertEqual(cmcc_sign.claimable_award_ids(status), [])


class TestAuditFixes11To16(unittest.TestCase):
    """覆盖审查报告 11~16 项的并发、台账、轮转日志、路径合并、前端与隔离修复。"""

    def test_atomic_write_concurrent_leaves_no_tmp(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "shared.json"
            errors = []

            def worker(tid):
                try:
                    for i in range(15):
                        common.atomic_write_text(p, f'{{"t": {tid}, "i": {i}}}')
                except Exception as e:
                    errors.append(e)

            threads = [threading.Thread(target=worker, args=(k,)) for k in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertTrue(p.is_file())
            self.assertIn('"i":', p.read_text(encoding="utf-8"))
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

    def test_task_runner_logs_since_thread_safe(self):
        runner = dashboard.TaskRunner()
        errors = []
        done = threading.Event()

        def writer():
            try:
                for i in range(250):
                    runner.push(f"line-{i}")
            except Exception as e:
                errors.append(e)
            finally:
                done.set()

        def reader():
            try:
                while not done.is_set():
                    rows = runner.logs_since(0)
                    seqs = [r["seq"] for r in rows]
                    if seqs != sorted(seqs):
                        errors.append("non-monotonic seq")
                        break
            except Exception as e:
                errors.append(e)

        tw = threading.Thread(target=writer)
        tr = threading.Thread(target=reader)
        tr.start()
        tw.start()
        tw.join()
        tr.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(runner.logs_since(0)), 250)

    def test_run_xxl_skips_mutual_after_first(self):
        calls = []

        def fake_run(script, conf, args, timeout, **_kw):
            calls.append((conf.name, list(args)))
            return (conf.stem, True, 0.1, "ok")

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs_fj").mkdir()
            (base / "configs_fj" / "fj1.json").write_text('{"phone":"13800001234"}', encoding="utf-8")
            (base / "configs_fj" / "fj2.json").write_text('{"phone":"13900005678"}', encoding="utf-8")
            (base / "cmcc_xiaoxiaole.py").write_text("# stub\n", encoding="utf-8")
            with mock.patch.object(run_all, "BASE", base), \
                 mock.patch.object(run_all, "load_policy",
                                   return_value={"xxl": {"tasks": True, "star": 3, "gap": 12}}), \
                 mock.patch.object(run_all, "run_script", side_effect=fake_run), \
                 redirect_stdout(io.StringIO()):
                run_all.run_xxl(dry_run=False, times=5)
        self.assertEqual(len(calls), 2)
        by_name = dict(calls)
        self.assertIn("--tasks", by_name["fj1.json"])
        self.assertNotIn("--skip-mutual", by_name["fj1.json"])
        self.assertIn("--tasks", by_name["fj2.json"])
        self.assertIn("--skip-mutual", by_name["fj2.json"])

    def test_run_xxl_passes_auto_times(self):
        """新号金币换来的体力会超过 5 局，自动模式要把 --auto-times 透传给子进程。"""
        calls = []

        def fake_run(script, conf, args, timeout, **_kw):
            calls.append((conf.name, list(args)))
            return (conf.stem, True, 0.1, "ok")

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs_fj").mkdir()
            (base / "configs_fj" / "fj1.json").write_text('{"phone":"13800001234"}', encoding="utf-8")
            (base / "cmcc_xiaoxiaole.py").write_text("# stub\n", encoding="utf-8")
            with mock.patch.object(run_all, "BASE", base), \
                 mock.patch.object(run_all, "load_policy", return_value={"xxl": {"tasks": False}}), \
                 mock.patch.object(run_all, "run_script", side_effect=fake_run), \
                 redirect_stdout(io.StringIO()):
                run_all.run_xxl(dry_run=False, times=5, auto_times=True)
        self.assertEqual(len(calls), 1)
        self.assertIn("--auto-times", calls[0][1])
        self.assertEqual(calls[0][1][calls[0][1].index("--times") + 1], "5")

    @unittest.skipUnless(HAS_CRYPTO, "需要 pycryptodome")
    def test_mutual_assist_uses_file_lock(self):
        locks = []
        real_lock = XXL.file_lock

        @contextmanager
        def spy_lock(path, timeout=20.0):
            locks.append(Path(path))
            with real_lock(path, timeout=timeout):
                yield

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs_fj").mkdir()
            (base / "configs_fj" / "fj1.json").write_text('{"bearer_token":"t1"}', encoding="utf-8")
            (base / "configs_fj" / "fj2.json").write_text('{"bearer_token":"t2"}', encoding="utf-8")
            assist = base / "gui_data" / "xxl_assist_state.json"

            def fake_get(_s, path, params=None):
                if path.startswith("share/"):
                    return {"code": "0000", "data": "INVITE"}
                return {"code": "0000", "msg": "ok"}

            with mock.patch.object(XXL, "BASE", base), \
                 mock.patch.object(XXL, "ASSIST_STATE", assist), \
                 mock.patch.object(XXL, "file_lock", spy_lock), \
                 mock.patch.object(XXL, "get_json", side_effect=fake_get), \
                 redirect_stdout(io.StringIO()):
                XXL.mutual_assist()
            self.assertEqual(locks, [assist])
            self.assertTrue(assist.is_file())
            st = json.loads(assist.read_text(encoding="utf-8"))
            self.assertIn("fj1|fj2", st)

    @unittest.skipUnless(HAS_CRYPTO, "需要 pycryptodome")
    def test_mutual_assist_skips_known_dead(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs_fj").mkdir()
            for n in ("fj1", "fj2", "fj3"):
                (base / "configs_fj" / f"{n}.json").write_text(
                    json.dumps({"bearer_token": "t" + n}), encoding="utf-8")
            assist = base / "gui_data" / "xxl_assist_state.json"
            calls = []

            def fake_get(s, path, params=None):
                calls.append((s, path))
                return {"code": "0000", "data": "INVITE", "msg": "ok"}

            with mock.patch.object(XXL, "BASE", base),                  mock.patch.object(XXL, "ASSIST_STATE", assist),                  mock.patch.object(XXL, "known_dead", lambda f: Path(f).stem == "fj2"),                  mock.patch.object(XXL, "make_session", lambda tok: tok),                  mock.patch.object(XXL, "get_json", side_effect=fake_get),                  redirect_stdout(io.StringIO()):
                XXL.mutual_assist()
            self.assertNotIn("tfj2", [s for s, _ in calls])
            st = json.loads(assist.read_text(encoding="utf-8"))
            self.assertEqual(list(st), ["fj1|fj3"])

    @unittest.skipUnless(HAS_CRYPTO, "需要 pycryptodome")
    def test_mutual_assist_reports_no_fresh_pairs(self):
        """本月号对用完后明确提示，不再静默跳过。"""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "configs_fj").mkdir()
            for n in ("fj1", "fj2"):
                (base / "configs_fj" / f"{n}.json").write_text(
                    json.dumps({"bearer_token": "t" + n}), encoding="utf-8")
            assist = base / "gui_data" / "xxl_assist_state.json"
            assist.parent.mkdir(parents=True, exist_ok=True)
            assist.write_text(json.dumps({"fj1|fj2": time.strftime("%Y-%m")}), encoding="utf-8")
            calls = []

            with mock.patch.object(XXL, "BASE", base), \
                 mock.patch.object(XXL, "ASSIST_STATE", assist), \
                 mock.patch.object(XXL, "get_json", side_effect=lambda *a, **k: calls.append(a)), \
                 redirect_stdout(io.StringIO()) as out:
                XXL.mutual_assist()
            self.assertIn("本月所有号对都已互点过", out.getvalue())
            self.assertEqual(calls, [])

    def test_awards_view_dup_consistency_and_load_awards_kind(self):
        now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "awards.json"
            # 构造同秒两张 1 元券（allow_dup=True 场景）、一条未标记 ignored 的话费手气红包、
            # 以及一条旧流水里 kind 写错成 other 的流量包
            p.write_text(json.dumps({"records": [
                {"at": now_s, "account": "13800001234", "source": "游戏币",
                 "name": "1元话费券", "kind": "fee", "size_mb": 0.0, "yuan": 1.0,
                 "need_recharge": False, "ignored": False, "url": ""},
                {"at": now_s, "account": "13800001234", "source": "游戏币",
                 "name": "1元话费券", "kind": "fee", "size_mb": 0.0, "yuan": 1.0,
                 "need_recharge": False, "ignored": False, "url": ""},
                {"at": now_s, "account": "13800001234", "source": "天天大转盘",
                 "name": "2-3元话费券手气红包", "kind": "fee", "size_mb": 0.0, "yuan": 3.0,
                 "need_recharge": False, "ignored": False, "url": ""},
                {"at": now_s, "account": "13800001234", "source": "每日签到",
                 "name": "1GB流量日包", "kind": "other", "size_mb": 1024.0, "yuan": 0.0,
                 "need_recharge": False, "ignored": False, "url": ""},
            ]}, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(common, "AWARDS_FILE", p):
                recs = common.load_awards()
                flow_row = [r for r in recs if r["name"] == "1GB流量日包"][0]
                self.assertEqual(flow_row["kind"], "flow")
                v = dashboard._awards_view()
        fee_recent = [r for r in v["recent"] if r["name"] == "1元话费券"]
        self.assertEqual(len(fee_recent), 2)
        self.assertEqual(v["month"]["fee_count"], 2)
        self.assertEqual(v["fee_total"], 2)
        self.assertEqual(v["fee_yuan_total"], 2.0)

    def test_mail_watch_log_rotation(self):
        import mail_watch as MW
        self.assertEqual(MW.DEFAULTS["provider"], "qq")
        self.assertEqual(MW.DEFAULTS["host"], "imap.qq.com")
        with mock.patch.object(MW, "conf", return_value={"enabled": True}), \
             mock.patch.object(MW, "should_check", side_effect=AssertionError("不应覆盖传入 cfg")), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(MW.run_once({"enabled": False}), 0)

        with tempfile.TemporaryDirectory() as td:
            log1 = Path(td) / "mw.log"
            with mock.patch.object(MW, "run_once", lambda cfg: print("mw_line") or 0), \
                 mock.patch.object(MW, "conf", return_value={}), \
                 mock.patch.object(sys, "argv", ["mail_watch.py", "--once", "--log", str(log1)]), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(MW.main(), 0)
            self.assertIn("mw_line", log1.read_text(encoding="utf-8"))

    def test_pull_token_phone_save_preserves_existing_fields(self):
        import pull_token_phone as PTP
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "1234.json"
            cfg.write_text(json.dumps({
                "phone": "13800001234",
                "bearer_token": "old",
                "prize_prefer": "fee",
                "bark_url": "https://bark.example/k",
            }), encoding="utf-8")
            PTP.save_bass_config(cfg, "13800001234", "new-tok")
            saved = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(saved["bearer_token"], "new-tok")
            self.assertEqual(saved["prize_prefer"], "fee")
            self.assertEqual(saved["bark_url"], "https://bark.example/k")

    def test_frontend_audit_12_13_fixes(self):
        html = dashboard.load_frontend_bundle()
        self.assertNotIn("_stateFail.reloaded", html)
        self.assertIn("FAIL_RELOAD_KEY", html)
        self.assertIn("MAIL_PRESETS[prov]", html)
        self.assertIn("MobileMailWatch", html)
        self.assertIn("run_mail_watch.bat", html)
        self.assertNotIn("7 个计划任务", html)


class TestAuditFixesP0Remaining(unittest.TestCase):
    """覆盖 P0 剩余项（#1、#3、#4、#6）：福建喂养/任务不短路、双平台隔离、累计签到归因。"""

    def test_daily_nothing_to_do_respects_feed_and_tasks(self):
        today = datetime.now().strftime("%Y-%m-%d")
        base_acc = {
            "tiers_date": today,
            "feed_reward_date": today,
            "feed_reward": None,
            "tiers": [{"status": "RECEIVED"}] * 3,
            "sign": {"today": True},
        }
        with tempfile.TemporaryDirectory() as td:
            ds = Path(td) / "gui_data" / "daily_state.json"
            ds.parent.mkdir()
            with mock.patch.object(cmcc_fj, "BASE", Path(td)):
                ds.write_text(json.dumps({"fj1": dict(base_acc)}), encoding="utf-8")
                self.assertTrue(cmcc_fj.daily_nothing_to_do("fj1"))
                self.assertFalse(cmcc_fj.daily_nothing_to_do("fj1", need_feed=True))
                self.assertFalse(cmcc_fj.daily_nothing_to_do("fj1", need_tasks=True))
                self.assertFalse(cmcc_fj.daily_nothing_to_do("fj1", need_fb_tasks=True))

                done_acc = dict(base_acc, tasks_date=today, fb_tasks_date=today)
                ds.write_text(json.dumps({"fj1": done_acc}), encoding="utf-8")
                self.assertTrue(cmcc_fj.daily_nothing_to_do("fj1", need_tasks=True, need_fb_tasks=True))
                self.assertFalse(cmcc_fj.daily_nothing_to_do("fj1", need_feed=True, need_tasks=True))

    def test_cmcc_fj_daily_only_runs_feed_and_tasks_and_marks_done(self):
        today = datetime.now().strftime("%Y-%m-%d")
        done_tiers = [{"taskName": "t1", "fodder": 150, "taskStatus": "RECEIVED"},
                      {"taskName": "t2", "fodder": 250, "taskStatus": "RECEIVED"},
                      {"taskName": "t3", "fodder": 350, "taskStatus": "RECEIVED"}]
        post_paths = []
        fed = []

        def fake_call(s, cfg, key, retries=1, extra=None):
            if key == "index_info":
                return {"ok": True, "data": {"fodderSurplus": 500, "feedCountToday": 0}}
            if key == "sign_info":
                return {"ok": True, "data": {"todaySign": "True", "openSignTime": "True",
                                             "cycleToday": 3, "signDateList": []}}
            if key == "daily_list":
                return {"ok": True, "data": done_tiers}
            if key == "lucky_bag":
                return {"ok": True, "data": {"currentFeedCount": 1, "nextTriggerCount": 10, "needMoreFeeds": 9}}
            if key == "stage_info":
                return {"ok": True, "data": {"feedFodders": 0, "stageInfo": {"stageName": "1阶", "feedNeedFodderCount": 5000}}}
            if key == "fb_index":
                return {"ok": True, "data": {"exchangeFlow": 0, "exchangeFlowUnit": "MB", "exchangeFlowValue": 0, "hasTaskToDo": False}}
            if key == "task_list":
                return {"ok": True, "data": [{"id": 11, "taskName": "逛一逛", "taskStatus": "UN_DO", "completeType": "VISIT"}]}
            if key == "fb_tasks":
                posted = any(p == cmcc_fj.EP["fb_do_task"] for p, _ in post_paths)
                return {"ok": True, "data": [{"id": 22, "taskTitle": "浏览", "taskCycle": 0,
                                              "completeStatus": "1" if posted else "2"}]}
            if key == "next_receive":
                return {"ok": True, "data": {"taskStatus": "RECEIVED"}}
            return {"ok": True, "data": {}}

        def fake_post(s, cfg, path, retries=1, extra=None):
            post_paths.append((path, extra))
            return {"ok": True, "code": "0000", "msg": "ok", "data": {}}

        def fake_feed(s, cfg, args, res, prize_kind, key, track_daily):
            fed.append((key, args.feed))
            res["feeds"] = 1
            return 1

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ds = base / "gui_data" / "daily_state.json"
            ds.parent.mkdir()
            ds.write_text(json.dumps({"fj": {
                "tiers_date": today, "feed_reward_date": today, "feed_reward": None,
                "tiers": [{"status": "RECEIVED"}] * 3, "sign": {"today": True},
            }}), encoding="utf-8")
            cfg = {"bearer_token": "x" * 36, "app_id": "0", "phone": "13800001234"}
            argv = ["cmcc_fj.py", "--config", "fj.json", "--daily-only", "--feed", "2", "--tasks", "--fb-tasks"]
            with mock.patch.object(cmcc_fj, "BASE", base), \
                 mock.patch.object(cmcc_fj, "load_config", lambda p: cfg), \
                 mock.patch.object(cmcc_fj, "new_session", lambda c: object()), \
                 mock.patch.object(cmcc_fj, "call", fake_call), \
                 mock.patch.object(cmcc_fj, "call_post", fake_post), \
                 mock.patch.object(cmcc_fj, "run_feed", fake_feed), \
                 mock.patch.object(cmcc_fj, "pause", lambda *a, **k: None), \
                 mock.patch.object(cmcc_fj, "emit_result", lambda *a, **k: None), \
                 mock.patch.object(cmcc_fj.time, "sleep", lambda *_: None), \
                 mock.patch.object(sys, "argv", argv), \
                 redirect_stdout(io.StringIO()):
                rc = cmcc_fj.main()
            self.assertEqual(rc, 0)
            self.assertEqual(fed, [("fj", 2)])
            self.assertTrue(any("/task/doTask/11" in p for p, _ in post_paths))
            self.assertTrue(any(p == cmcc_fj.EP["fb_do_task"] for p, _ in post_paths))
            with mock.patch.object(cmcc_fj, "BASE", base):
                self.assertTrue(cmcc_fj.daily_nothing_to_do("fj", need_tasks=True, need_fb_tasks=True))

            # 次轮仅带 --tasks --fb-tasks（不带 --feed）时应直接 1 秒短路，不再触发接口
            post_paths.clear()
            argv2 = ["cmcc_fj.py", "--config", "fj.json", "--daily-only", "--tasks", "--fb-tasks"]
            with mock.patch.object(cmcc_fj, "BASE", base), \
                 mock.patch.object(cmcc_fj, "load_config", lambda p: cfg), \
                 mock.patch.object(cmcc_fj, "new_session", lambda c: object()), \
                 mock.patch.object(cmcc_fj, "call", side_effect=AssertionError("不应再发请求")), \
                 mock.patch.object(cmcc_fj, "emit_result", lambda *a, **k: None), \
                 mock.patch.object(sys, "argv", argv2), \
                 redirect_stdout(io.StringIO()):
                rc2 = cmcc_fj.main()
            self.assertEqual(rc2, 0)

    def test_cmcc_fj_only_skips_sign_and_daily_reward(self):
        """--only：手动只勾某项时，不连带签到/领每日奖励。"""
        seen = []

        def fake_call(s, cfg, key, retries=1, extra=None):
            seen.append(key)
            if key == "index_info":
                return {"ok": True, "data": {"fodderSurplus": 500, "feedCountToday": 0}}
            if key == "sign_info":
                # 未签且已到开放时间：没有 --only 时必然会 do_sign
                return {"ok": True, "data": {"todaySign": "False", "openSignTime": "True",
                                             "cycleToday": 3, "signDateList": []}}
            if key == "daily_list":
                # 有待领档位：没有 --only 时必然会 daily_receive
                return {"ok": True, "data": [{"taskName": "t1", "fodder": 150,
                                              "currentTask": True, "taskStatus": "UN_DO"}]}
            if key == "lucky_bag":
                return {"ok": True, "data": {"currentFeedCount": 1, "nextTriggerCount": 10}}
            if key == "stage_info":
                return {"ok": True, "data": {"feedFodders": 0,
                                             "stageInfo": {"stageName": "1阶", "feedNeedFodderCount": 5000}}}
            if key == "fb_index":
                return {"ok": True, "data": {"exchangeFlow": 0, "exchangeFlowUnit": "MB",
                                             "exchangeFlowValue": 0}}
            if key == "fb_tasks":
                return {"ok": True, "data": []}
            return {"ok": True, "data": {}}

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = {"bearer_token": "x" * 36, "app_id": "0", "phone": "13800001234"}
            argv = ["cmcc_fj.py", "--config", "fj.json", "--only"]
            with mock.patch.object(cmcc_fj, "BASE", base), \
                 mock.patch.object(cmcc_fj, "load_config", lambda p: cfg), \
                 mock.patch.object(cmcc_fj, "new_session", lambda c: object()), \
                 mock.patch.object(cmcc_fj, "call", fake_call), \
                 mock.patch.object(cmcc_fj, "pause", lambda *a, **k: None), \
                 mock.patch.object(cmcc_fj, "emit_result", lambda *a, **k: None), \
                 mock.patch.object(sys, "argv", argv), \
                 redirect_stdout(io.StringIO()):
                rc = cmcc_fj.main()
            self.assertEqual(rc, 0)
            self.assertNotIn("do_sign", seen, "--only 不得签到")
            self.assertNotIn("daily_receive", seen, "--only 不得领每日奖励")

    def test_shared_key_dual_platform_routing_and_stats_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            data = base / "gui_data"
            data.mkdir()
            (base / "configs").mkdir()
            (base / "configs_fj").mkdir()
            (base / "configs" / "1234.json").write_text(
                json.dumps({"phone": "13800001234", "app_token": "tok_q"}), encoding="utf-8")
            (base / "configs_fj" / "1234.json").write_text(
                json.dumps({"phone": "13800001234", "bearer_token": "tok_b"}), encoding="utf-8")
            sf = data / "stats.json"
            # 预设一份旧版仅含全国字段的裸 key 历史，验证平滑迁移且不会串到福建卡
            sf.write_text(json.dumps({
                "1234": {"sign_days": 8, "today_signed_qwhd": dashboard.TODAY(), "token_qwhd": "ok",
                         "history": [{"date": dashboard.TODAY(), "flow_mb": 200.0, "tasks": 1, "feeds": 0}],
                         "flow_mb_total": 200.0}
            }), encoding="utf-8")

            started = []

            class FakeRunner:
                running = False
                label = ""

                def start(self, label, cmd, parser=None, shell=False):
                    started.append((label, list(cmd), parser))
                    return True

            with mock.patch.object(dashboard, "BASE", base), \
                 mock.patch.dict(os.environ, {"CMCC_DASHBOARD_DATA": str(sf.parent)}), \
                 mock.patch.object(dashboard, "RUNNER", FakeRunner()), \
                 mock.patch.object(dashboard, "preflight", return_value=(True, "ok")), \
                 mock.patch.object(dashboard, "_sched_state", return_value=[]):
                r_bass = dashboard.do_action({"action": "bass_run", "key": "1234"})
                r_probe = dashboard.do_action({"action": "bass_probe", "key": "1234"})
                r_qwhd = dashboard.do_action({"action": "qwhd_run", "key": "1234"})
                self.assertTrue(r_bass["ok"] and r_probe["ok"] and r_qwhd["ok"])
                self.assertIn("configs_fj", " ".join(started[0][1]))
                self.assertIn("configs_fj", " ".join(started[1][1]))
                self.assertIn("configs" + os.sep + "1234.json", " ".join(started[2][1]))

                dashboard.parse_qwhd_output(
                    started[2][2][1],
                    '@@RESULT {"plat":"qwhd","token":"ok","sign_days":9,"today_signed":true,"flow_mb":100}'
                )
                dashboard.parse_bass_output(
                    started[0][2][1],
                    '@@RESULT {"plat":"bass","token":"ok","fodder":600,"stage":"2阶 0/5000","today_signed":true,"feeds":2}'
                )
                state = dashboard.build_state()

            plats = state["accounts"][0]["plats"]
            self.assertEqual(plats["qwhdhub"]["stats"]["sign_days"], 9)
            self.assertEqual(plats["qwhdhub"]["stats"]["flow_mb_total"], 300.0)
            self.assertEqual(plats["BASS"]["stats"]["fodder"], 600)
            self.assertEqual(plats["BASS"]["stats"]["feeds_total"], 2)
            self.assertNotIn("fodder", plats["qwhdhub"]["stats"])
            self.assertNotIn("sign_days", plats["BASS"]["stats"])

    def test_claim_task_awards_handles_int_id_fullmark_and_fallback_name(self):
        status = {
            "taskAwardChance": [],
            "accumulateTaskInfo": [{"id": 272903, "lackDay": None, "status": None, "lotteryText": "21签200MB日包"}],
            "fullmarkTask": {"id": 999, "lackDay": None, "status": None, "prize": {"name": "满签500MB包"}},
        }

        class FakeResp:
            def __init__(self, tid):
                self.tid = str(tid)

            def json(self):
                # 模拟服务端成功但 data 未回传 prizeName，需回落到活动池名称
                return {"code": "SUCCESS", "msg": "ok", "data": {}}

        s = mock.Mock()
        s.post.side_effect = lambda url, **kw: FakeResp(url.rsplit("/", 1)[-1])
        with tempfile.TemporaryDirectory() as td:
            awards = Path(td) / "awards.json"
            with mock.patch.object(common, "AWARDS_FILE", awards), \
                 mock.patch.object(cmcc_sign, "record_award",
                                   side_effect=lambda *a, **k: common.record_award(*a, **k)), \
                 mock.patch.object(cmcc_sign.time, "sleep", lambda *_: None):
                lines = cmcc_sign.claim_task_awards(s, "https://wx.10086.cn/", status, account="13800001234")
            recs = json.loads(awards.read_text(encoding="utf-8"))["records"]
        self.assertTrue(any("21签200MB日包" in ln for ln in lines))
        self.assertTrue(any("满签500MB包" in ln for ln in lines))
        self.assertEqual([r["name"] for r in recs], ["21签200MB日包", "满签500MB包"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
