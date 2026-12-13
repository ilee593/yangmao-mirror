"""Docker/远程访问的准入与容器内调度测试。

这些用例不启动真实服务、不派生进程、不发网络请求：只校验配置解析、
请求准入判断和纯计算的调度时刻。
"""
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离真实全局配置
import dashboard  # noqa: E402
from cmcc_platform import docker_runner  # noqa: E402


def _handler(headers, auth=None):
    handler = dashboard.Handler.__new__(dashboard.Handler)
    handler.headers = dict(headers)
    if auth is not None:
        handler.server = types.SimpleNamespace(auth=auth)
    return handler


REMOTE = dashboard.ServerAuth(
    True, "s3cret-token", frozenset({"nas.example:8765", "127.0.0.1:8765"}))


class TestServerConfig(unittest.TestCase):
    def test_default_is_local_and_needs_no_token(self):
        cfg = dashboard.build_server_config("127.0.0.1", 8765, "", None)
        self.assertFalse(cfg.remote)
        self.assertEqual(cfg.token, "")
        self.assertEqual(cfg.authorities, frozenset())

    def test_localhost_stays_local(self):
        self.assertFalse(dashboard.build_server_config("localhost", 8765, "").remote)

    def test_remote_without_token_is_refused(self):
        with self.assertRaises(ValueError):
            dashboard.build_server_config("0.0.0.0", 8765, "", None)
        with self.assertRaises(ValueError):
            dashboard.build_server_config("192.168.1.10", 8765, "", None)

    def test_remote_with_token_builds_loopback_authorities(self):
        cfg = dashboard.build_server_config("0.0.0.0", 8765, "tok")
        self.assertTrue(cfg.remote)
        self.assertIn("0.0.0.0:8765", cfg.authorities)
        # 容器 HEALTHCHECK 走 127.0.0.1，必须默认放行
        self.assertIn("127.0.0.1:8765", cfg.authorities)
        self.assertIn("localhost:8765", cfg.authorities)

    def test_explicit_authorities_win(self):
        cfg = dashboard.build_server_config("0.0.0.0", 8765, "tok", "nas.example:8765")
        self.assertEqual(cfg.authorities, frozenset({"nas.example:8765"}))

    def test_token_file_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token"
            path.write_text("  file-token \n", encoding="utf-8")
            with mock.patch.dict(os.environ, {dashboard.TOKEN_FILE_ENV: str(path)}):
                self.assertEqual(dashboard.load_token(), "file-token")

    def test_explicit_token_beats_file(self):
        with mock.patch.dict(os.environ, {dashboard.TOKEN_ENV: "env-token",
                                          dashboard.TOKEN_FILE_ENV: "/nonexistent"}):
            self.assertEqual(dashboard.load_token("explicit"), "explicit")


class TestRequestAuthorization(unittest.TestCase):
    def test_local_mode_keeps_existing_behaviour(self):
        self.assertTrue(_handler({"Host": "127.0.0.1:8765"})._authorized())
        self.assertFalse(_handler({"Host": "evil.example:8765"})._authorized())
        self.assertFalse(_handler({"Host": "127.0.0.1:8765",
                                   "Origin": "https://evil.example"})._authorized())

    def test_remote_requires_bearer_on_every_request(self):
        good = {"Host": "nas.example:8765",
                "Origin": "https://nas.example:8765",
                "Authorization": "Bearer s3cret-token"}
        self.assertTrue(_handler(good, REMOTE)._authorized())
        self.assertFalse(_handler({k: v for k, v in good.items()
                                   if k != "Authorization"}, REMOTE)._authorized())
        self.assertFalse(_handler({**good, "Authorization": "Bearer wrong"}, REMOTE)._authorized())
        self.assertFalse(_handler({**good, "Authorization": "s3cret-token"}, REMOTE)._authorized())

    def test_remote_rejects_untrusted_host_and_origin(self):
        h = _handler({"Host": "evil.example:8765",
                      "Authorization": "Bearer s3cret-token"}, REMOTE)
        self.assertFalse(h._authorized())
        h = _handler({"Host": "nas.example:8765",
                      "Origin": "https://evil.example",
                      "Authorization": "Bearer s3cret-token"}, REMOTE)
        self.assertFalse(h._authorized())
        # 无 Origin（同源导航/健康检查）是允许的
        h = _handler({"Host": "nas.example:8765",
                      "Authorization": "Bearer s3cret-token"}, REMOTE)
        self.assertTrue(h._authorized())

    def test_http_get_is_also_gated(self):
        h = _handler({"Host": "nas.example:8765", "Authorization": "Bearer wrong"}, REMOTE)
        h.path = "/api/state"
        sent = []
        h._json = lambda obj, code=200: sent.append(code)
        h.do_GET()
        self.assertEqual(sent, [403])

    def test_make_server_default_binds_loopback(self):
        server, err = dashboard.make_server("127.0.0.1", 0)
        try:
            self.assertEqual(err, "")
            self.assertEqual(server.server_address[0], "127.0.0.1")
            self.assertEqual(server.auth, dashboard.LOCAL_AUTH)
        finally:
            server.server_close()


class _FakeProc:
    """假的 Popen：不派生真实进程，只按 ``code`` 回答 poll()。"""

    def __init__(self, code=None):
        self.code = code
        self.pid = 4242

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        return self.code

    def terminate(self):
        pass

    def kill(self):
        pass


class TestDockerRunner(unittest.TestCase):
    def test_default_plan_matches_dashboard(self):
        self.assertEqual(docker_runner.DEFAULT_PLAN, dict(dashboard.SCHED_PLAN))
        self.assertEqual(set(docker_runner.DEFAULT_PLAN), set(dashboard.SCHED_DEF))
        # 非 daily 触发都要有间隔映射，漏一个会 KeyError 或静默跑错频率
        triggers = {v[2] for v in dashboard.SCHED_DEF.values()} - {"daily"}
        self.assertTrue(triggers <= set(docker_runner.INTERVALS), triggers)

    def test_next_run_15m_is_quarter_hour(self):
        self.assertEqual(docker_runner.next_run("15m", "00:00",
                                                datetime(2026, 12, 5, 12, 3)),
                         datetime(2026, 12, 5, 12, 15))
        self.assertEqual(docker_runner.next_run("15m", "00:00",
                                                datetime(2026, 12, 5, 12, 15)),
                         datetime(2026, 12, 5, 12, 30))

    def test_next_run_daily(self):
        now = datetime(2026, 12, 5, 10, 0)
        self.assertEqual(docker_runner.next_run("daily", "11:40", now),
                         datetime(2026, 12, 5, 11, 40))
        self.assertEqual(docker_runner.next_run("daily", "11:40",
                                                datetime(2026, 12, 5, 12, 0)),
                         datetime(2026, 12, 6, 11, 40))

    def test_next_run_interval_is_strictly_future(self):
        self.assertEqual(docker_runner.next_run("hourly", "06:00",
                                                datetime(2026, 12, 5, 6, 0, 30)),
                         datetime(2026, 12, 5, 7, 0))
        self.assertEqual(docker_runner.next_run("hourly", "06:00",
                                                datetime(2026, 12, 5, 5, 59)),
                         datetime(2026, 12, 5, 6, 0))
        self.assertEqual(docker_runner.next_run("10m", "00:00",
                                                datetime(2026, 12, 5, 12, 3)),
                         datetime(2026, 12, 5, 12, 10))

    def test_tick_launches_due_task_once_with_persistent_log(self):
        fired = []
        fixed = datetime(2026, 12, 5, 11, 40)
        definitions = {"morning": dashboard.SCHED_DEF["morning"]}
        runner = docker_runner.DockerRunner(
            definitions, {"morning": "11:40"},
            launch=lambda kind, args: fired.append((kind, args)),
            now=lambda: fixed, python="/usr/bin/python3",
            base="/app", log_dir="/data/logs")

        self.assertEqual(runner.tick(fixed), ["morning"])
        self.assertEqual([k for k, _ in fired], ["morning"])
        _, args = fired[0]
        self.assertTrue(any(str(a).endswith("run_all.py") for a in args))
        log = [a for a in args if Path(a).name == "morning.log"]
        self.assertEqual(len(log), 1)
        self.assertEqual(Path(log[0]), Path("/data/logs/morning.log"))

        # 同一时刻再 tick 不会重复触发
        self.assertEqual(runner.tick(fixed), [])

    def test_not_due_does_not_launch(self):
        fired = []
        runner = docker_runner.DockerRunner(
            {"morning": dashboard.SCHED_DEF["morning"]}, {"morning": "11:40"},
            launch=lambda kind, args: fired.append(kind),
            now=lambda: datetime(2026, 12, 5, 11, 39),
            base="/app", log_dir="/data/logs")
        self.assertEqual(runner.tick(datetime(2026, 12, 5, 11, 39)), [])
        self.assertEqual(fired, [])

    def test_launch_failure_does_not_block_other_due_tasks(self):
        """同一轮里第一个任务启动抛错，后面到期的任务仍要被调度。"""
        fixed = datetime(2026, 12, 5, 11, 40)
        attempts, fired = [], []
        definitions = {"morning": dashboard.SCHED_DEF["morning"],
                       "daily": dashboard.SCHED_DEF["morning"]}

        def launch(kind, args):
            attempts.append(kind)
            if kind == "morning":
                raise OSError("spawn failed")
            fired.append(kind)

        runner = docker_runner.DockerRunner(
            definitions, {"morning": "11:40", "daily": "11:40"},
            launch=launch, now=lambda: fixed, base="/app", log_dir="/data/logs")

        self.assertEqual(runner.tick(fixed), ["daily"])
        self.assertEqual(attempts, ["morning", "daily"])
        self.assertEqual(fired, ["daily"])
        self.assertIn("spawn failed", runner.status["morning"]["error"])
        self.assertEqual(runner.status["morning"]["runs"], 0)

        # 失败的不会被下个 tick 立刻重试，而是隔 LAUNCH_RETRY（5 分钟）再试
        self.assertEqual(runner.tick(datetime(2026, 12, 5, 11, 41)), [])
        self.assertEqual(attempts, ["morning", "daily"])
        self.assertEqual(runner.next_at["morning"], datetime(2026, 12, 5, 11, 45))
        self.assertEqual(runner.tick(datetime(2026, 12, 5, 11, 45)), [])
        self.assertEqual(attempts, ["morning", "daily", "morning"])

    def test_reap_records_exit_code_and_finish_time(self):
        fixed = datetime(2026, 12, 5, 11, 40)
        proc = _FakeProc()
        runner = docker_runner.DockerRunner(
            {"morning": dashboard.SCHED_DEF["morning"]}, {"morning": "11:40"},
            launch=lambda kind, args: proc, now=lambda: fixed,
            base="/app", log_dir="/data/logs")

        runner.tick(fixed)
        self.assertIsNone(runner.status["morning"]["exit_code"])

        proc.code = 3
        later = datetime(2026, 12, 5, 11, 41)
        runner.tick(later)
        self.assertEqual(runner.status["morning"]["exit_code"], 3)
        self.assertEqual(runner.status["morning"]["finished"], later)
        self.assertEqual(runner.children, [])

    def test_running_task_is_not_started_twice(self):
        fixed = datetime(2026, 12, 5, 6, 0)
        proc = _FakeProc()          # 一直运行中
        launches = []
        runner = docker_runner.DockerRunner(
            {"daily": dashboard.SCHED_DEF["daily"]}, {"daily": "06:00"},
            launch=lambda kind, args: (launches.append(kind), proc)[1],
            now=lambda: fixed, base="/app", log_dir="/data/logs")

        self.assertEqual(runner.tick(fixed), ["daily"])
        # 一小时后再次到期，但上一次还在运行，不得重复启动
        self.assertEqual(runner.tick(datetime(2026, 12, 5, 7, 0)), [])
        self.assertEqual(launches, ["daily"])
        self.assertEqual(runner.next_at["daily"], datetime(2026, 12, 5, 8, 0))

        # 上一次结束后下一档正常启动
        proc.code = 0
        self.assertEqual(runner.tick(datetime(2026, 12, 5, 8, 0)), ["daily"])
        self.assertEqual(launches, ["daily", "daily"])

    def test_new_start_clears_previous_result(self):
        t0 = datetime(2026, 12, 5, 6, 0)
        procs = [_FakeProc(3), _FakeProc()]
        runner = docker_runner.DockerRunner(
            {"daily": dashboard.SCHED_DEF["daily"]}, {"daily": "06:00"},
            launch=lambda kind, args: procs.pop(0), now=lambda: t0,
            base="/app", log_dir="/data/logs")
        runner.tick(t0)
        # 第二档：先回收第一次（退出码 3），再启动新一轮，旧结果须清空
        runner.tick(datetime(2026, 12, 5, 7, 0))
        st = runner.status["daily"]
        self.assertIsNone(st["exit_code"])
        self.assertIsNone(st["finished"])
        self.assertEqual(st["started"], datetime(2026, 12, 5, 7, 0))
        self.assertEqual(st["runs"], 2)

    def test_running_check_does_not_repoll_after_reap(self):
        """reap 时还在跑、随后才退出：本轮仍视为运行中，不得漏记退出码另起一轮。"""
        t0 = datetime(2026, 12, 5, 6, 0)

        class _ExitsAfterFirstPoll(_FakeProc):
            def poll(self):
                code, self.code = self.code, 0
                return code

        proc = _ExitsAfterFirstPoll()
        launches = []
        runner = docker_runner.DockerRunner(
            {"daily": dashboard.SCHED_DEF["daily"]}, {"daily": "06:00"},
            launch=lambda kind, args: (launches.append(kind), proc)[1],
            now=lambda: t0, base="/app", log_dir="/data/logs")
        runner.tick(t0)
        self.assertEqual(runner.tick(datetime(2026, 12, 5, 7, 0)), [])
        self.assertEqual(launches, ["daily"])
        # 下一轮 reap 才记到退出码
        runner.tick(datetime(2026, 12, 5, 7, 30))
        self.assertEqual(runner.status["daily"]["exit_code"], 0)

    def test_stop_children_records_exit_code(self):
        t0 = datetime(2026, 12, 5, 6, 0)
        proc = _FakeProc()
        runner = docker_runner.DockerRunner(
            {"daily": dashboard.SCHED_DEF["daily"]}, {"daily": "06:00"},
            launch=lambda kind, args: proc, now=lambda: t0,
            base="/app", log_dir="/data/logs")
        runner._signal = lambda p, name: setattr(p, "code", -15)
        runner.tick(t0)
        runner._stop_children()
        self.assertEqual(runner.children, [])
        self.assertEqual(runner.status["daily"]["exit_code"], -15)
        self.assertEqual(runner.status["daily"]["finished"], t0)


class TestContainerArtifacts(unittest.TestCase):
    def _read(self, name):
        return (ROOT / name).read_text(encoding="utf-8")

    def test_dockerfile_is_multarch_headless_and_nonroot(self):
        text = self._read("Dockerfile")
        self.assertIn("FROM python:3.12-slim", text)
        self.assertIn("tini", text)
        self.assertIn("USER app", text)
        self.assertIn("HEALTHCHECK", text)
        self.assertIn("TARGETARCH", text)
        pip_lines = [line for line in text.splitlines() if "pip install" in line]
        self.assertTrue(pip_lines)
        self.assertFalse(any("pywebview" in line for line in pip_lines))
        self.assertNotIn("CMCC_DASH_TOKEN=", text)   # token 不得写入镜像

    def test_dockerignore_excludes_private_data(self):
        lines = {x.strip() for x in self._read(".dockerignore").splitlines()}
        for pattern in ("configs/", "configs_fj/", "gui_data/",
                        "incoming_har/", "logs/", "secrets/", "*.exe"):
            self.assertIn(pattern, lines)

    def test_dockerignore_excludes_large_untracked_artifacts(self):
        lines = {x.strip() for x in self._read(".dockerignore").splitlines()}
        for pattern in ("*.apk", "*.old", "_archive/", "_reverse/",
                        "har_analysis/", "probe_*.py"):
            self.assertIn(pattern, lines)
        # 控制台按钮直接调用这两个探针，不能一起被排除
        self.assertIn("!probe_fj.py", lines)
        self.assertIn("!probe_coupon_life.py", lines)

    def test_compose_persists_data_and_injects_secret(self):
        text = self._read("docker-compose.yml")
        self.assertIn("CMCC_DATA_DIR: /data", text)
        self.assertIn("cmcc-data:/data", text)
        self.assertIn("cmcc_dash_token", text)
        self.assertIn('127.0.0.1:8765:8765', text)
        self.assertIn("cmcc_platform.docker_runner", text)


if __name__ == "__main__":
    unittest.main()
