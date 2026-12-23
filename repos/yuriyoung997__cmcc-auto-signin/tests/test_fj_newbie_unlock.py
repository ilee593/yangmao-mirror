# -*- coding: utf-8 -*-
"""新人号福建养成：sign_info 回 1600 时自动领见面礼 + 首次喂养解锁（离线）。"""
import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_fj as FJ  # noqa: E402


def _meet_data(first=True, status="COMPLETED"):
    return {"ok": True, "code": "0000", "data": {
        "first": first,
        "taskDtoList": [{"id": 9, "taskName": "见面礼", "taskStatus": status,
                         "currentTask": True, "fodder": 100}],
    }}


def test_unlock_claims_meet_and_retries_sign(monkeypatch):
    """HAR 19:40：sign_info 1600 → doMeet 领见面礼 → sign_info 恢复 0000。"""
    calls = []

    def fake_call(s, cfg, key, **kw):
        calls.append(key)
        if key == "meet_task":
            return _meet_data()
        if key == "do_meet":
            return {"ok": True, "code": "0000",
                    "data": {"id": 10, "taskName": "第一轮"}}
        if key == "sign_info":
            return {"ok": True, "code": "0000",
                    "data": {"todaySign": False, "openSignTime": True}}
        raise AssertionError(key)

    res = {}
    monkeypatch.setattr(FJ, "call", fake_call)
    monkeypatch.setattr(FJ, "pause", lambda *a, **k: None)
    out = io.StringIO()
    with redirect_stdout(out):
        si = FJ.unlock_newbie_sign(None, {}, "0160", res)
    assert si["ok"] is True
    assert calls == ["meet_task", "do_meet", "sign_info"]
    assert res["meet_received"] == 100 and res["meet_round"] == "见面礼"
    assert "见面礼" in out.getvalue()


def test_unlock_feeds_once_if_sign_still_1600_after_meet(monkeypatch):
    """只领见面礼还不够时，补一次首次喂养；之后 sign_info 才恢复。"""
    signs = iter([
        {"ok": False, "code": "1600", "msg": "前置任务未完成"},
        {"ok": True, "code": "0000",
         "data": {"todaySign": False, "openSignTime": True}},
    ])
    calls = []

    def fake_call(s, cfg, key, **kw):
        calls.append(key)
        if key == "meet_task":
            return _meet_data()
        if key == "do_meet":
            return {"ok": True, "code": "0000", "data": {"taskName": "第一轮"}}
        if key == "sign_info":
            return next(signs)
        if key == "index_info":
            return {"ok": True, "code": "0000",
                    "data": {"first": True, "fodderSurplus": 300}}
        if key == "single_feed":
            return {"ok": True, "code": "0000", "data": None}
        raise AssertionError(key)

    res = {}
    monkeypatch.setattr(FJ, "call", fake_call)
    monkeypatch.setattr(FJ, "pause", lambda *a, **k: None)
    si = FJ.unlock_newbie_sign(None, {}, "0160", res)
    assert si["ok"] is True
    assert calls == ["meet_task", "do_meet", "sign_info", "index_info",
                     "single_feed", "sign_info"]
    assert res["feeds"] == 1


def test_unlock_never_feeds_when_first_is_false(monkeypatch):
    """first=False 说明不是未首次喂养的新号，不能乱扣饲料。"""
    calls = []

    def fake_call(s, cfg, key, **kw):
        calls.append(key)
        if key == "meet_task":
            return {"ok": True, "code": "0000",
                    "data": {"first": False, "taskDtoList": []}}
        if key == "sign_info":
            return {"ok": False, "code": "1600", "msg": "前置任务未完成"}
        if key == "index_info":
            return {"ok": True, "code": "0000",
                    "data": {"first": False, "fodderSurplus": 500}}
        raise AssertionError(key)

    monkeypatch.setattr(FJ, "call", fake_call)
    monkeypatch.setattr(FJ, "pause", lambda *a, **k: None)
    si = FJ.unlock_newbie_sign(None, {}, "0160", {})
    assert si["code"] == "1600"
    assert "single_feed" not in calls and "do_meet" not in calls


def test_unlock_does_not_feed_without_enough_fodder(monkeypatch):
    calls = []

    def fake_call(s, cfg, key, **kw):
        calls.append(key)
        if key == "meet_task":
            return _meet_data()
        if key == "do_meet":
            return {"ok": True, "code": "0000", "data": {"taskName": "第一轮"}}
        if key == "sign_info":
            return {"ok": False, "code": "1600", "msg": "前置任务未完成"}
        if key == "index_info":
            return {"ok": True, "code": "0000",
                    "data": {"first": True, "fodderSurplus": 30}}
        raise AssertionError(key)

    monkeypatch.setattr(FJ, "call", fake_call)
    monkeypatch.setattr(FJ, "pause", lambda *a, **k: None)
    FJ.unlock_newbie_sign(None, {}, "0160", {})
    assert "single_feed" not in calls


def test_unlock_non_new_account_1606_no_writes(monkeypatch):
    """老号 getMeetTask 回 1606 时不能 doMeet/喂养。"""
    calls = []

    def fake_call(s, cfg, key, **kw):
        calls.append(key)
        if key == "meet_task":
            return {"ok": False, "code": "1606", "msg": "非新人"}
        if key == "sign_info":
            return {"ok": False, "code": "1600", "msg": "前置任务未完成"}
        if key == "index_info":
            return {"ok": True, "code": "0000",
                    "data": {"first": False, "fodderSurplus": 500}}
        raise AssertionError(key)

    monkeypatch.setattr(FJ, "call", fake_call)
    monkeypatch.setattr(FJ, "pause", lambda *a, **k: None)
    FJ.unlock_newbie_sign(None, {}, "0160", {})
    assert "do_meet" not in calls and "single_feed" not in calls
