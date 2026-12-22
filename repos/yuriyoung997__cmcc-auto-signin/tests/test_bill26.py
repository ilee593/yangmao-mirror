# -*- coding: utf-8 -*-
"""2026年度通信人设（bill26）：接口解析、抽奖流程与接入测试（全部离线）。"""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_bill26  # noqa: E402
import cmcc_sign  # noqa: E402
import region  # noqa: E402


def _cfg():
    return SimpleNamespace(phone="13800001234", app_token="JSESSIONID=x; UID=u")


def _resp(data=None, code=0, msg="成功"):
    return {"code": code, "msg": msg, "data": data or {}}


def _entry(tickets=2, can_draw=True, report_ready=True):
    return _resp({"ticketCount": tickets, "canDraw": can_draw,
                  "reportReady": report_ready, "activityState": "NORMAL"})


def _draw(tickets, name):
    data = {"resultStatus": "WIN", "ticketCount": tickets, "prize": None}
    if name:
        data["prize"] = {"name": name, "jumpUrl": "https://touch.10086.cn/i/mobile/mycoupons.html"}
    return _resp(data)


def test_prize_of_win_and_empty():
    assert cmcc_bill26._prize_of(_draw(4, "1GB流量日包兑换券")) == (
        "1GB流量日包兑换券", "https://touch.10086.cn/i/mobile/mycoupons.html")
    assert cmcc_bill26._prize_of(_draw(4, "")) == ("", "")
    assert cmcc_bill26._prize_of(_draw(4, "谢谢参与")) == ("", "")


def test_run_dry_run_prepares_without_draw():
    calls = []

    def fake_post(s, referer, path, body=None, *, idem=""):
        calls.append((path, body, idem))
        if path == cmcc_bill26.P_ENTRY:
            return _entry(3)
        if path == cmcc_bill26.P_PREPARE:
            return _resp({"ticketCount": 3, "report": {"identityTag": "到哪都要炫2GB"}})
        raise AssertionError(path)

    with mock.patch.object(cmcc_bill26, "exchange_session",
                           return_value=(object(), "ref")), \
            mock.patch.object(cmcc_bill26, "_post", side_effect=fake_post), \
            mock.patch.object(cmcc_bill26.region, "offline", return_value=""):
        lines = cmcc_bill26.run(_cfg(), dry_run=True)
    assert calls == [("/entry", None, ""), ("/prepare", {"agree": 1}, "")]
    assert any("到哪都要炫2GB" in x for x in lines)
    assert any("抽奖券 3 张" in x for x in lines)
    assert any("dry-run" in x for x in lines)


def test_run_draws_until_tickets_exhausted_and_records_prize():
    draws = []

    def fake_post(s, referer, path, body=None, *, idem=""):
        if path == cmcc_bill26.P_ENTRY:
            return _entry(2)
        if path == cmcc_bill26.P_PREPARE:
            return _resp({"ticketCount": 2, "report": {"identityTag": "x"}})
        if path == cmcc_bill26.P_DRAW:
            draws.append(idem)
            if len(draws) == 1:
                return _draw(1, "1GB流量日包兑换券")
            return _draw(0, "")
        raise AssertionError(path)

    with mock.patch.object(cmcc_bill26, "exchange_session",
                           return_value=(object(), "ref")), \
            mock.patch.object(cmcc_bill26, "_post", side_effect=fake_post), \
            mock.patch.object(cmcc_bill26, "record_award") as rec, \
            mock.patch.object(cmcc_bill26.region, "offline", return_value=""), \
            mock.patch.object(cmcc_bill26.time, "sleep"):
        lines = cmcc_bill26.run(_cfg())
    assert len(draws) == 2 and len(set(draws)) == 2
    assert all(draws)
    rec.assert_called_once()
    args, kwargs = rec.call_args
    assert args[:3] == ("13800001234", cmcc_bill26.AWARD_SOURCE, "1GB流量日包兑换券")
    assert kwargs.get("allow_dup") is True
    assert any("抽中 1GB流量日包兑换券" in x for x in lines)
    assert any("未中奖" in x for x in lines)


def test_run_skips_draw_when_no_ticket_or_cannot_draw():
    for entry in (_entry(0), _entry(2, can_draw=False)):
        with mock.patch.object(cmcc_bill26, "exchange_session",
                               return_value=(object(), "ref")), \
                mock.patch.object(cmcc_bill26, "_post",
                                  side_effect=[entry, _resp({})]) as post, \
                mock.patch.object(cmcc_bill26.region, "offline", return_value=""):
            cmcc_bill26.run(_cfg())
        assert all(c.args[2] != cmcc_bill26.P_DRAW for c in post.call_args_list)


def test_run_entry_failure_is_soft():
    with mock.patch.object(cmcc_bill26, "exchange_session",
                           return_value=(object(), "ref")), \
            mock.patch.object(cmcc_bill26, "_post",
                              return_value={"code": "401", "msg": "未登陆"}), \
            mock.patch.object(cmcc_bill26.region, "offline", return_value=""):
        lines = cmcc_bill26.run(_cfg())
    assert len(lines) == 1 and "失败" in lines[0] and "401" in lines[0]


def test_region_and_pack_registered():
    assert region.ACTIVITIES["bill26"]["name"] == "2026年度通信人设"
    assert region.offline("bill26") == ""
    assert region.applies("bill26", "731", "0731") is True


def test_cmcc_sign_bill26_flag_passed_to_run():
    fake_cfg = SimpleNamespace(validate=lambda: None)
    with mock.patch.object(sys, "argv", ["cmcc_sign.py", "--bill26"]), \
            mock.patch.object(cmcc_sign, "Config", return_value=fake_cfg), \
            mock.patch.object(cmcc_sign, "run", return_value=0) as run:
        assert cmcc_sign.main() == 0
    assert run.call_args.kwargs.get("bill26") is True


def test_post_sets_idempotency_header_on_draw():
    seen = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"code": 0, "data": {}}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["url"] = url
        seen["headers"] = headers
        return Resp()

    s = SimpleNamespace(post=fake_post)
    with mock.patch.object(cmcc_bill26, "api_headers", return_value={"login-check": "1"}):
        cmcc_bill26._post(s, cmcc_bill26.BILL26_URL, cmcc_bill26.P_DRAW, {},
                          idem="abc123")
    assert seen["url"] == cmcc_bill26.API + cmcc_bill26.P_DRAW
    assert seen["headers"]["Idempotency-Key"] == "abc123"
    assert seen["headers"]["login-check"] == "1"
