# -*- coding: utf-8 -*-
"""灵犀福利官打卡：卡片解析、频道映射、软失败与策略包参数校验。

全部离线：不登录、不触网；网络函数都用 mock 替换。
"""
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_lingxi  # noqa: E402
import region  # noqa: E402
import strategy  # noqa: E402


def _card(top="追剧视频日", page="1126082530", token="abc%3D%3D"):
    return {
        "data": {
            "cardslots": [{
                "cardName": "灵犀福利官打卡入口",
                "showText": "去打卡",
                "descriptionText": "看视频至高享100元话费",
                "topText": top,
                "rtnText": (f"https://wx.10086.cn/qwhdhub/diy-client/{page}"
                            f"?A_C_CODE=10hep1ZhkL&channelId=P00000154511"
                            f"&lingxi_sign_token={token}"),
            }]
        }
    }


def _sse(card=None):
    content = "今日活动推荐\n<card>" + json.dumps(card or _card(), ensure_ascii=False) + "</card>"
    return json.dumps({"data": {"type": "Txt", "content": content}, "code": 0},
                      ensure_ascii=False)


def _cfg():
    return SimpleNamespace(app_token="a=1; UID=uid123; b=2", voucher_uid="")


def test_uid_from_cookie():
    assert cmcc_lingxi._uid_from_cookie("a=1; UID=mhrz123; b=2") == "mhrz123"
    assert cmcc_lingxi._uid_from_cookie("UID=x") == "x"
    assert cmcc_lingxi._uid_from_cookie("") == ""


def test_extract_cards():
    cards = cmcc_lingxi.extract_cards(_sse())
    assert len(cards) == 1
    card = cards[0]
    assert card["top"] == "追剧视频日"
    assert card["page_id"] == "1126082530"
    assert card["token"] == "abc=="
    assert card["url"].startswith("https://wx.10086.cn/qwhdhub/diy-client/1126082530?")


def test_extract_cards_ignores_non_txt_and_missing_token():
    assert cmcc_lingxi.extract_cards("") == []
    assert cmcc_lingxi.extract_cards(json.dumps({"data": {"type": "Bubble"}})) == []
    bad = _card(token="")
    assert cmcc_lingxi.extract_cards(_sse(bad)) == []


def test_channel_builtin():
    card = {"top": "追剧视频日", "page_id": "1126082530"}
    assert cmcc_lingxi._channel_for(card) == "SUNDAY_ACTIVITY"


def test_channel_pack_override():
    card = {"top": "一豆赢惊喜", "page_id": "1126099999"}
    with mock.patch.object(cmcc_lingxi, "_pack_channels",
                           return_value={"一豆赢惊喜": "BEAN_ACTIVITY"}):
        assert cmcc_lingxi._channel_for(card) == "BEAN_ACTIVITY"


def test_channel_override_wins():
    card = {"top": "追剧视频日", "page_id": "1126082530"}
    assert cmcc_lingxi._channel_for(card, "CUSTOM") == "CUSTOM"


def test_weekday_channel_fallback():
    import datetime as dt
    assert cmcc_lingxi._weekday_channel(dt.date(2026, 12, 22)) == "TUESDAY_ACTIVITY"
    assert cmcc_lingxi._weekday_channel(dt.date(2026, 12, 13)) == "SUNDAY_ACTIVITY"
    card = {"top": "签到有礼", "page_id": "1021122301"}
    with mock.patch.object(cmcc_lingxi, "_pack_channels", return_value={}), \
            mock.patch.object(cmcc_lingxi, "_weekday_channel",
                              return_value="TUESDAY_ACTIVITY"):
        assert cmcc_lingxi._channel_for(card) == "TUESDAY_ACTIVITY"


def _run(**kw):
    with mock.patch.object(cmcc_lingxi.region, "offline", return_value=""), \
            mock.patch.object(cmcc_lingxi, "_auth_code", return_value="auth"), \
            mock.patch.object(cmcc_lingxi, "_chat", return_value=_sse()):
        return cmcc_lingxi.run_lingxi(_cfg(), s=object(), referer="", **kw)


def test_run_dry_run_does_not_clock_in():
    with mock.patch.object(cmcc_lingxi, "_clock_in") as clock:
        lines = _run(dry_run=True)
    assert clock.call_count == 0
    assert "dry-run" in lines[0] and "SUNDAY_ACTIVITY" in lines[0]


def test_run_success_posts_token_and_channel():
    with mock.patch.object(cmcc_lingxi, "_clock_in",
                           return_value={"code": "SUCCESS"}) as clock:
        lines = _run()
    assert "打卡成功" in lines[0]
    args, kwargs = clock.call_args
    assert args[1]["token"] == "abc=="
    assert args[2] == "SUNDAY_ACTIVITY"


def test_run_no_card_is_soft_failure():
    with mock.patch.object(cmcc_lingxi, "_auth_code", return_value="auth"), \
            mock.patch.object(cmcc_lingxi, "_chat", return_value=""):
        with mock.patch.object(cmcc_lingxi, "_clock_in") as clock:
            lines = cmcc_lingxi.run_lingxi(_cfg(), s=object(), referer="")
    assert clock.call_count == 0
    assert "未拿到今日卡片" in lines[0]


def test_run_unknown_channel_skips_clock_in():
    with mock.patch.object(cmcc_lingxi, "_auth_code", return_value="auth"), \
            mock.patch.object(cmcc_lingxi, "_chat",
                              return_value=_sse(_card(top="一豆赢惊喜", page="1126099999"))), \
            mock.patch.object(cmcc_lingxi, "_pack_channels", return_value={}), \
            mock.patch.object(cmcc_lingxi, "_weekday_channel", return_value=""), \
            mock.patch.object(cmcc_lingxi, "_clock_in") as clock:
        lines = cmcc_lingxi.run_lingxi(_cfg(), s=object(), referer="")
    assert clock.call_count == 0
    assert "channelName" in lines[0]


def test_run_already_clocked_in_text_is_success():
    done = 'data:{"data":{"type":"Txt","content":"您已完成今日**签到有礼**打卡，真棒！"}}'
    with mock.patch.object(cmcc_lingxi.region, "offline", return_value=""), \
            mock.patch.object(cmcc_lingxi, "_auth_code", return_value="auth"), \
            mock.patch.object(cmcc_lingxi, "_chat", return_value=done):
        lines = cmcc_lingxi.run_lingxi(_cfg(), s=object(), referer="")
    assert lines == ["灵犀福利官: 今日已打卡"]


def test_region_registered():
    assert region.ACTIVITIES["lingxi"]["name"] == "灵犀福利官"
    assert region.applies("lingxi", "731", "0731") is True


def test_strategy_channels_validator():
    check = strategy.PARAMS["lingxi"]["channels"]
    assert check({"追剧视频日": "SUNDAY_ACTIVITY"}) == {"追剧视频日": "SUNDAY_ACTIVITY"}
    with pytest.raises(strategy.PackError):
        check({"追剧视频日": "not a channel"})
    with pytest.raises(strategy.PackError):
        check({"": "X"})
    with pytest.raises(strategy.PackError):
        check(["not", "a", "dict"])


def _har_entry(url, *, method="POST", headers=None, body=None, response=""):
    return {
        "request": {"url": url, "method": method,
                    "headers": headers or [],
                    "postData": {"text": json.dumps(body or {}, ensure_ascii=False)}},
        "response": {"content": {"text": response}},
    }


def _write_har(tmp_path, entries):
    p = Path(tmp_path) / "test.har"
    p.write_text(json.dumps({"log": {"entries": entries}}, ensure_ascii=False), encoding="utf-8")
    return str(p)


def _full_har_entries():
    card_url = ("https://wx.10086.cn/qwhdhub/diy-client/1126082530"
                "?A_C_CODE=10hep1ZhkL&lingxi_sign_token=abc%3D%3D")
    return [
        _har_entry("https://wx.10086.cn/qwhdsso/appTokenLogin",
                   body={"token": "JSESSIONID=abc; UID=uid123; ticketID=NingBo"}),
        _har_entry("https://client.app.coc.10086.cn/SessionServer-orange/checkIsValid",
                   headers=[{"name": "cookie",
                             "value": "JSESSIONID=abc; UID=uid123; ticketID=NingBo"}]),
        _har_entry("https://wx.10086.cn/qwhdhub/api/mark/user/info",
                   response=json.dumps({"data": {"nickName": "173****4167"}})),
        _har_entry("https://wx.10086.cn/api/nguac/model/sso/jsession",
                   body={"jsessionid": "js", "uid": "uid123"},
                   response=json.dumps({"rtnCode": "0", "bean": {"authCode": "auth"}})),
        _har_entry("https://h.app.coc.10086.cn/lingxi/api/v1/chat",
                   headers=[{"name": "authtoken", "value": "auth"}],
                   body={"msg": "灵犀福利官", "tokenId": "js", "sessionId": "s"},
                   response=_sse()),
        _har_entry("https://wx.10086.cn/qwhdhub/api/diyLxWelfareOfficer/diyFinishClockIn",
                   headers=[{"name": "cookie", "value": "QWHD_SESSION_TOKEN=qs; qwhd_center_router=ly"},
                            {"name": "referer", "value": card_url}],
                   body={"lxParam": "abc==", "channelName": "SUNDAY_ACTIVITY"}),
    ]


def test_extract_har_all_tokens(tmp_path):
    info = cmcc_lingxi.extract_har(_write_har(tmp_path, _full_har_entries()))
    assert info["phone_tail"] == "4167"
    assert info["app_token"].startswith("JSESSIONID=abc")
    assert info["app_session"].startswith("JSESSIONID=abc")
    assert info["qwqd_session"] == "qs"
    assert info["uid"] == "uid123"
    assert info["app_jsid"] == "abc"
    assert info["ticket"] == "NingBo"
    assert info["auth"] == "auth"
    assert info["lx_param"] == "abc=="
    assert info["channel"] == "SUNDAY_ACTIVITY"
    assert info["card"]["token"] == "abc=="
    assert info["referer"].startswith("https://wx.10086.cn/qwhdhub/diy-client/1126082530")


def test_run_from_har_dry_run(tmp_path):
    path = _write_har(tmp_path, _full_har_entries())
    with mock.patch.object(cmcc_lingxi, "_clock_in") as clock:
        lines = cmcc_lingxi.run_from_har(path, dry_run=True)
    assert clock.call_count == 0
    assert "dry-run" in lines[0] and "SUNDAY_ACTIVITY" in lines[0]


def test_run_from_har_replay(tmp_path):
    path = _write_har(tmp_path, _full_har_entries())
    with mock.patch.object(cmcc_lingxi, "_clock_in",
                           return_value={"code": "SUCCESS"}) as clock:
        lines = cmcc_lingxi.run_from_har(path)
    assert "打卡成功" in lines[0]
    args, _ = clock.call_args
    assert args[1]["token"] == "abc=="
    assert args[2] == "SUNDAY_ACTIVITY"


def test_run_from_har_uses_fresh_session_with_config(tmp_path):
    path = _write_har(tmp_path, _full_har_entries())
    with mock.patch.object(cmcc_lingxi, "exchange_session",
                           return_value=(object(), "")) as exchange, \
            mock.patch.object(cmcc_lingxi, "_clock_in",
                              return_value={"code": "SUCCESS"}) as clock:
        lines = cmcc_lingxi.run_from_har(path, config_path="configs/4167.json")
    assert "打卡成功" in lines[0]
    assert exchange.call_count == 1
    assert clock.call_args[0][1]["token"] == "abc=="


def test_save_app_session_writes_config_with_backup(tmp_path):
    cfg = Path(tmp_path) / "4167.json"
    cfg.write_text(json.dumps({"phone": "13800001234", "app_token": "old"}), encoding="utf-8")
    line = cmcc_lingxi.save_app_session(str(cfg),
                                        "JSESSIONID=abc; UID=uid123; ticketID=NingBo")
    assert "已把 App 会话写入" in line
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data["app_token"].startswith("JSESSIONID=abc")
    assert data["phone"] == "13800001234"
    assert (Path(tmp_path) / "4167.json.bak").exists()


def test_save_app_session_rejects_missing_cookie(tmp_path):
    cfg = Path(tmp_path) / "4167.json"
    cfg.write_text("{}", encoding="utf-8")
    assert "没有 App 会话 Cookie" in cmcc_lingxi.save_app_session(str(cfg), "")


def test_save_and_load_token_state(tmp_path):
    cfg = Path(tmp_path) / "4167.json"
    cfg.write_text(json.dumps({"phone": "13800001234"}), encoding="utf-8")
    with mock.patch.object(cmcc_lingxi, "app_base", return_value=tmp_path):
        line = cmcc_lingxi.save_token_state(
            str(cfg), {"lx_param": "abc==", "channel": "SUNDAY_ACTIVITY",
                       "referer": "https://wx.10086.cn/qwhdhub/diy-client/1126082530"})
        assert "已保存今日 token" in line
        data = cmcc_lingxi.load_token_state(str(cfg))
        assert data["token"] == "abc=="
        assert data["channel"] == "SUNDAY_ACTIVITY"
        assert data["date"] == cmcc_lingxi._today_str()
        # 过期（不是今天）就不返回
        path = cmcc_lingxi._token_state_file("phone:13800001234")
        stale = json.loads(path.read_text(encoding="utf-8"))
        stale["date"] = "2020-01-01"
        path.write_text(json.dumps(stale), encoding="utf-8")
        assert cmcc_lingxi.load_token_state(str(cfg)) is None


def test_token_state_isolated_by_full_account_identity():
    assert cmcc_lingxi._token_state_file("phone:13800001234") != \
           cmcc_lingxi._token_state_file("phone:account-b-1234")
    assert cmcc_lingxi._token_state_key("phone:13800001234") != \
           cmcc_lingxi._token_state_key("phone:account-b-1234")


def test_run_lingxi_uses_cached_token():
    cfg = SimpleNamespace(config_path="configs/4167.json", phone="13800001234",
                          app_token="", voucher_uid="")
    cached = {"token": "abc==", "channel": "SUNDAY_ACTIVITY",
              "referer": "https://wx.10086.cn/qwhdhub/diy-client/1126082530"}
    with mock.patch.object(cmcc_lingxi.region, "offline", return_value=""), \
            mock.patch.object(cmcc_lingxi, "load_token_state", return_value=cached), \
            mock.patch.object(cmcc_lingxi, "_clock_in",
                              return_value={"code": "SUCCESS"}) as clock:
        lines = cmcc_lingxi.run_lingxi(cfg, s=object())
    assert "打卡成功（今日缓存 token）" in lines[0]
    assert clock.call_args[0][1]["token"] == "abc=="
    assert clock.call_args[0][2] == "SUNDAY_ACTIVITY"


def test_run_from_har_without_lingxi_token(tmp_path):
    entries = [_har_entry("https://wx.10086.cn/qwhdsso/appTokenLogin",
                          headers=[{"name": "cookie", "value": "QWHD_SESSION_TOKEN=qs"}],
                          body={"token": "JSESSIONID=abc; UID=uid; ticketID=NingBo"})]
    lines = cmcc_lingxi.run_from_har(_write_har(tmp_path, entries), dry_run=True)
    assert "没找到 lingxi_sign_token" in lines[0]
