# -*- coding: utf-8 -*-
"""降低 /api/state 延迟的两块改造：

1. 计划任务状态改成 stale-while-revalidate：缓存过期时先返回旧值、后台刷新，
   请求线程不再等 PowerShell（Windows 最长 12 秒）；
2. 纯「读文件 → 解析」的结果按 (路径, mtime_ns, size) 缓存，文件不变就不重复解析，
   但依赖「今天」的派生结果必须每次现算，跨天要更新。
"""

import json
import os
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离真实全局配置（见 tests/_guard.py）
import common  # noqa: E402
import dashboard  # noqa: E402


def _reset_sched():
    with dashboard._SCHED_LOCK:
        dashboard._SCHED_CACHE.update(at=0.0, data=[], ok=None, th=None)


@pytest.fixture(autouse=True)
def _clean_caches():
    _reset_sched()
    dashboard._READ_CACHE.clear()
    yield
    _reset_sched()
    dashboard._READ_CACHE.clear()


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """把控制台要读的所有文件都指到临时目录，避免碰项目数据。"""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("CMCC_DASHBOARD_DATA", str(data))
    monkeypatch.setattr(common, "AWARDS_FILE", tmp_path / "awards.json")
    monkeypatch.setattr(common, "POLICY_FILE", tmp_path / "policy.json")
    monkeypatch.setattr(common, "GLOBAL_SETTINGS_FILE", tmp_path / "settings.json")
    # 账号目录枚举不缓存，测试里直接给空列表，免得读真实 configs/
    monkeypatch.setattr(dashboard, "scan_accounts", lambda: [])
    return data


def _write_json(p: Path, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


# ----------------------------------------------------------------------
# 计划任务：stale-while-revalidate
# ----------------------------------------------------------------------

def test_stale_cache_returns_old_data_without_sync_read(monkeypatch):
    """缓存过期时不能同步起 PowerShell，只触发一次后台刷新。"""
    monkeypatch.setattr(dashboard, "IS_WIN", True)
    with dashboard._SCHED_LOCK:
        dashboard._SCHED_CACHE.update(at=time.time() - 1000, data=[{"name": "old"}], ok=True)
    calls = []

    def slow_run(*a, **k):
        time.sleep(0.25)
        calls.append(1)
        return mock.Mock(stdout=b"[]")

    monkeypatch.setattr(dashboard.subprocess, "run", slow_run)

    t0 = time.time()
    first = dashboard._sched_state(ttl=90)     # 过期：先给旧值
    second = dashboard._sched_state(ttl=90)    # 刷新还在跑：不该再起第二个
    elapsed = time.time() - t0

    assert elapsed < 0.2, "过期时请求线程不该等刷新"
    assert first == [{"name": "old"}] and second == [{"name": "old"}]
    assert calls == [], "后台刷新尚未完成，请求路径不能同步读"

    dashboard._sched_wait()
    assert len(calls) == 1, "同一时刻只该有一个后台刷新"


def test_ttl_zero_still_reads_synchronously(monkeypatch):
    """ttl<=0 是显式同步读（注册/注销后看真值），保留阻塞语义。"""
    monkeypatch.setattr(dashboard, "IS_WIN", True)
    with dashboard._SCHED_LOCK:
        dashboard._SCHED_CACHE.update(at=time.time() - 1000, data=[{"name": "old"}], ok=True)
    calls = []
    payload = json.dumps([{"name": "fresh", "state": "Ready", "at": "",
                           "next": "", "last": "", "code": 0}]).encode()

    def fake_run(*a, **k):
        calls.append(1)
        return mock.Mock(stdout=payload)

    monkeypatch.setattr(dashboard.subprocess, "run", fake_run)

    out = dashboard._sched_state(ttl=0)
    assert len(calls) == 1, "ttl=0 必须当场读"
    assert out[0]["name"] == "fresh"


def test_build_state_does_not_block_on_expired_sched(monkeypatch, isolated):
    """/api/state（build_state）在缓存过期时同样不阻塞。"""
    monkeypatch.setattr(dashboard, "IS_WIN", True)
    with dashboard._SCHED_LOCK:
        dashboard._SCHED_CACHE.update(at=time.time() - 1000, data=[{"name": "old"}], ok=True)
    calls = []

    def slow_run(*a, **k):
        time.sleep(0.3)
        calls.append(1)
        return mock.Mock(stdout=b"[]")

    monkeypatch.setattr(dashboard.subprocess, "run", slow_run)

    t0 = time.time()
    state = dashboard.build_state()
    elapsed = time.time() - t0

    assert elapsed < 0.2
    assert state["sched"] == [{"name": "old"}]
    assert calls == []
    dashboard._sched_wait()
    assert len(calls) == 1


# ----------------------------------------------------------------------
# 文件读取缓存
# ----------------------------------------------------------------------

def test_cached_json_invalidates_after_content_change(tmp_path):
    p = tmp_path / "x.json"
    p.write_text('{"n": 1}', encoding="utf-8")
    assert dashboard._cached_json(p, {}) == {"n": 1}
    assert dashboard._cached_json(p, {}) == {"n": 1}      # 命中缓存

    p.write_text('{"n": 222}', encoding="utf-8")          # 内容/大小都变
    assert dashboard._cached_json(p, {}) == {"n": 222}


def test_cached_json_reloads_even_if_size_is_same(tmp_path):
    p = tmp_path / "x.json"
    p.write_text('{"n":1}', encoding="utf-8")
    assert dashboard._cached_json(p, {}) == {"n": 1}
    p.write_text('{"n":2}', encoding="utf-8")             # 同样长度，只有 mtime 变
    # 部分 Windows 文件系统 mtime 精度只有 1 秒；显式把 mtime 推后，避免同刻写入命中旧缓存
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    assert dashboard._cached_json(p, {}) == {"n": 2}


def test_cached_json_missing_file_returns_default(tmp_path):
    p = tmp_path / "gone.json"
    assert dashboard._cached_json(p, {}) == {}
    p.write_text('{"a": 1}', encoding="utf-8")
    assert dashboard._cached_json(p, {}) == {"a": 1}
    p.unlink()
    assert dashboard._cached_json(p, {}) == {}, "删除后必须回退默认值，不能给旧值"


def test_cached_json_returns_deep_copy(tmp_path):
    p = tmp_path / "x.json"
    p.write_text('{"a": {"b": 1}}', encoding="utf-8")
    first = dashboard._cached_json(p, {})
    first["a"]["b"] = 99
    assert dashboard._cached_json(p, {})["a"]["b"] == 1, "调用方改动不能污染缓存"


def test_build_state_does_not_cache_month_sums(isolated):
    """build_state 对 stats 的就地 v.update(_month_sums(v)) 不能写回缓存。"""
    _write_json(isolated / "stats.json", {
        "BASS:13800138000": {"history": [{"date": "2026-01-05", "flow_mb": 100.0,
                                          "tasks": 2, "feeds": 0}]},
    })
    with mock.patch.object(dashboard, "TODAY", lambda: "2026-01-05"):
        st1 = dashboard.build_state()["stats"]["BASS:13800138000"]
    assert st1["flow_mb_month"] == 100.0
    st1["flow_mb_month"] = -1                              # 故意改返回值

    with mock.patch.object(dashboard, "TODAY", lambda: "2026-01-06"):
        st2 = dashboard.build_state()["stats"]["BASS:13800138000"]
    assert st2["flow_mb_month"] == 100.0, "同月内仍应现算，而不是缓存了被改过的值"
    with mock.patch.object(dashboard, "TODAY", lambda: "2026-02-01"):
        st3 = dashboard.build_state()["stats"]["BASS:13800138000"]
    assert st3["flow_mb_month"] == 0.0, "跨月后派生结果必须更新"


def test_build_state_does_not_reparse_unchanged_files(monkeypatch, isolated):
    """连续两次 build_state，没变化的文件不该被重复读取/解析。"""
    _write_json(isolated / "stats.json", {"k": {"sign_days": 3}})
    _write_json(isolated / "mail_settings.json", {"enabled": True, "password": "secret"})
    _write_json(common.POLICY_FILE, {"luck": True})
    _write_json(common.GLOBAL_SETTINGS_FILE, {"bark_url": "https://example.com/x"})
    _write_json(common.AWARDS_FILE, {"records": []})

    watched = {str(isolated / "stats.json"), str(isolated / "mail_settings.json"),
               str(common.POLICY_FILE), str(common.GLOBAL_SETTINGS_FILE),
               str(common.AWARDS_FILE)}
    reads = {}
    real_text, real_bytes = Path.read_text, Path.read_bytes

    def counting_text(self, *a, **k):
        reads[str(self)] = reads.get(str(self), 0) + 1
        return real_text(self, *a, **k)

    def counting_bytes(self, *a, **k):
        reads[str(self)] = reads.get(str(self), 0) + 1
        return real_bytes(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting_text)
    monkeypatch.setattr(Path, "read_bytes", counting_bytes)

    first = dashboard.build_state()
    after_first = {p: reads.get(p, 0) for p in watched}
    second = dashboard.build_state()

    assert first["mail"]["password"] == "******"
    assert second["mail"]["password"] == "******", "脱敏逻辑保持不变"
    for p in watched:
        assert after_first[p] >= 1, f"{p} 第一次应被读取"
        assert reads.get(p, 0) == after_first[p], f"文件没变，{p} 不该被重复解析"


def test_awards_view_today_updates_across_days(isolated):
    """到账台账的 today/month 是派生结果，不能跨天复用缓存。"""
    _write_json(common.AWARDS_FILE, {"records": [
        {"at": "2026-01-05 09:00:00", "name": "1GB流量日包",
         "account": "13800138000", "source": "每日签到", "size_mb": 1024.0},
    ]})
    with mock.patch.object(dashboard, "TODAY", lambda: "2026-01-05"):
        v1 = dashboard._awards_view()
    assert v1["today"]["flow_mb"] == 1024.0
    assert v1["month"]["flow_mb"] == 1024.0

    with mock.patch.object(dashboard, "TODAY", lambda: "2026-01-06"):
        v2 = dashboard._awards_view()
    assert v2["today"]["flow_mb"] == 0.0, "换一天后「今天」必须清零"
    assert v2["month"]["flow_mb"] == 1024.0, "同月累计还在"


def test_build_state_does_not_mutate_shared_cache(isolated):
    """/api/state 路径共享缓存对象（不深拷，深拷比 json.loads 还慢）：
    build_state 就地补的月度合计、调用方对结果的修改都不能写回缓存。"""
    stats = isolated / "stats.json"
    _write_json(stats, {"qwhdhub:13800138000": {"history": [], "flow_mb": 1}})
    first = dashboard.build_state()
    first["stats"]["qwhdhub:13800138000"]["flow_mb"] = 999
    cached = dashboard._cached_json(stats, {}, copy=False)
    assert cached["qwhdhub:13800138000"] == {"history": [], "flow_mb": 1}
    second = dashboard.build_state()
    assert second["stats"]["qwhdhub:13800138000"]["flow_mb"] == 1


def test_failed_sched_read_backs_off(monkeypatch):
    """读失败也要记时间：否则每秒一次的轮询会接连起 PowerShell。"""
    monkeypatch.setattr(dashboard, "IS_WIN", False)
    reads = []

    class Boom:
        def query(self):
            reads.append(1)
            raise RuntimeError("blocked")

    monkeypatch.setattr(dashboard, "_scheduler", lambda: Boom())
    dashboard._sched_read_sync()
    assert dashboard._SCHED_CACHE["ok"] is False
    for _ in range(5):
        dashboard._sched_state()
    dashboard._sched_wait(5)
    assert len(reads) == 1, "失败后 30s 内不应再次读取"


def test_failed_read_is_not_cached(tmp_path, monkeypatch):
    """临时占用/权限错误回退默认值，但不能把默认值缓存下来。"""
    p = tmp_path / "s.json"
    _write_json(p, {"a": 1})
    real = Path.read_text
    fails = {"n": 1}

    def flaky(self, *a, **k):
        if self == p and fails["n"]:
            fails["n"] -= 1
            raise PermissionError("locked")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky)
    assert dashboard._cached_json(p, {}) == {}
    assert dashboard._cached_json(p, {}) == {"a": 1}


def test_same_signature_still_rereads_after_max_age(tmp_path, monkeypatch):
    """签名相同（低精度时间戳 + 同大小替换）时，最多 _READ_CACHE_MAX_AGE 后也会重读。"""
    p = tmp_path / "s.json"
    _write_json(p, {"v": 1})
    monkeypatch.setattr(dashboard, "_file_sig", lambda _p: ("fixed",))
    clock = {"t": 1000.0}
    monkeypatch.setattr(dashboard.time, "monotonic", lambda: clock["t"])
    assert dashboard._cached_json(p, {}) == {"v": 1}
    _write_json(p, {"v": 2})
    assert dashboard._cached_json(p, {}) == {"v": 1}         # 签名没变，仍命中
    clock["t"] += dashboard._READ_CACHE_MAX_AGE + 1
    assert dashboard._cached_json(p, {}) == {"v": 2}


def test_action_invalidates_read_cache(tmp_path, monkeypatch):
    """本进程的保存动作结束后整表失效，保存完立刻读必是新值。"""
    p = tmp_path / "s.json"
    _write_json(p, {"v": 1})
    monkeypatch.setattr(dashboard, "_file_sig", lambda _p: ("fixed",))
    assert dashboard._cached_json(p, {}) == {"v": 1}

    def act(body, accts):
        _write_json(p, {"v": 2})
        return {"ok": True}

    monkeypatch.setitem(dashboard._ACTIONS, "_t_write", act)
    monkeypatch.setattr(dashboard, "scan_accounts", lambda: [])
    dashboard.do_action({"action": "_t_write"})
    assert dashboard._cached_json(p, {}) == {"v": 2}


def test_stale_background_read_cannot_overwrite_explicit_refresh(monkeypatch):
    """后台旧查询先开始、显式刷新后结束：旧结果不得覆盖新结果。"""
    import threading
    monkeypatch.setattr(dashboard, "IS_WIN", False)
    bg_started, release_bg = threading.Event(), threading.Event()

    class Sched:
        def query(self):
            if threading.current_thread() is not threading.main_thread():
                bg_started.set()
                assert release_bg.wait(5)
                return [{"name": "old"}]
            return [{"name": "new"}]

    monkeypatch.setattr(dashboard, "_scheduler", lambda: Sched())
    dashboard._sched_bg_refresh()
    assert bg_started.wait(5)
    fresh = dashboard._act_sched_refresh({}, [])["sched"]
    assert [d["name"] for d in fresh] == ["new"]
    release_bg.set()
    dashboard._sched_wait(5)
    assert [d["name"] for d in dashboard._SCHED_CACHE["data"]] == ["new"]
