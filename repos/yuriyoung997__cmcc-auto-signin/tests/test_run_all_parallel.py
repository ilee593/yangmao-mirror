# -*- coding: utf-8 -*-
"""run_all 顶层平台/活动并行调度的回归测试（全部离线）。"""
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_sign  # noqa: E402
import run_all  # noqa: E402


def test_independent_jobs_run_concurrently():
    barrier = threading.Barrier(2, timeout=5)

    def job():
        # 串行执行时第一个任务会卡在 barrier 上超时，测试即失败
        barrier.wait()
        return [("p", "acct", True, 0.0)]

    out = run_all._run_jobs([("a", job), ("b", job)])
    assert set(out) == {"a", "b"}
    assert out["a"] == [("p", "acct", True, 0.0)]
    assert out["b"] == [("p", "acct", True, 0.0)]


def test_dependent_job_waits_for_prerequisite():
    order = []

    def luck_job():
        time.sleep(0.05)
        order.append("luck")
        return [("luck", "x", True, 0.0)]

    def xunbao_job():
        order.append("xunbao")
        return [("xunbao", "x", True, 0.0)]

    out = run_all._run_jobs(
        [("xunbao", xunbao_job), ("luck", luck_job)],
        {"xunbao": {"luck"}},
    )
    assert order == ["luck", "xunbao"]
    assert out["xunbao"] and out["luck"]


def test_job_output_is_buffered_and_printed(capsys):
    def make(tag, delay):
        def job():
            time.sleep(delay)
            print(tag + "-line")
            return []
        return job

    run_all._run_jobs([("a", make("A", 0.05)), ("b", make("B", 0.0))])
    out = capsys.readouterr().out
    assert out.count("A-line") == 1
    assert out.count("B-line") == 1


def test_exchange_session_serializes_same_account_jwt_cache():
    events = []

    class FakeLock:
        def __init__(self, path, timeout):
            events.append(("lock", str(path), timeout))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            events.append(("unlock",))
            return False

    cfg = SimpleNamespace(phone="13800001234")
    with mock.patch.object(cmcc_sign, "jwt_cache_file", return_value=Path("jwt.json")), \
            mock.patch.object(cmcc_sign, "file_lock", FakeLock), \
            mock.patch.object(cmcc_sign, "_exchange_session_impl",
                              return_value=("s", "r")) as impl:
        assert cmcc_sign.exchange_session(cfg) == ("s", "r")
        assert impl.call_count == 1
        assert events == [("lock", "jwt.json", 300), ("unlock",)]

    events.clear()
    with mock.patch.object(cmcc_sign, "jwt_cache_file") as cache_file, \
            mock.patch.object(cmcc_sign, "file_lock", FakeLock), \
            mock.patch.object(cmcc_sign, "_exchange_session_impl",
                              return_value=("s", "r")):
        assert cmcc_sign.exchange_session(cfg, use_jwt_cache=False) == ("s", "r")
        cache_file.assert_not_called()
    assert events == []
