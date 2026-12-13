"""App 原生会话签名链与 HAR xk 导入的离线测试（不联网）。"""
from __future__ import annotations

import json
import sys

import pytest

import cmcc_session
import run_all
from cmcc_session import (
    REFRESH_PATH,
    aes_cbc_b64,
    build_refresh_body,
    decrypt_req_body,
    device_profile_from_dict,
    jsessionid_of,
    load_device_profile,
    md5_hex,
    refresh_app_session,
    xk_from_token,
)
from har_import import parse_har_text

DUMMY_XK = "a" * 72
DUMMY_DEVICE = {
    "sn": "iPhone11,6", "imei": "A1C862F4CC5F41BCA26D692E5218C1D",
    "cid": "b" * 64, "ctid": "A1C862F4CC5F41BCA26D692E5218C1DE",
    "ak": "F5AA34B89513F0D087CA0EF11A3277469DC74905",
    "t": "736d0e77311dec8256290a15b9bb22f7",
    "sp": "1242x2688", "sb": "apple", "sv": "18.7.9", "nt": "3",
    "en": "0", "xc": "B2000", "ua": "ChinaMobile/12.5.9 (iPhone; iOS 18.7.9; Scale/3.00)",
}


@pytest.fixture(autouse=True)
def _isolate_device_file(tmp_path, monkeypatch):
    """测试不读真实 configs/_device.json。"""
    monkeypatch.setattr(cmcc_session, "DEVICE_FILE", tmp_path / "_device.json")


def test_xk_roundtrip():
    token = aes_cbc_b64(f"{DUMMY_XK}_{REFRESH_PATH}_1796811352905_27673138")
    assert xk_from_token(token) == DUMMY_XK
    assert xk_from_token("not-base64!") == ""


def test_jsessionid_and_body():
    assert jsessionid_of("JSESSIONID=abc-123; UID=x") == "abc-123"
    body = build_refresh_body({"phone": "13800138000", "xk": DUMMY_XK,
                               "province_code": "591", "city_code": "0596"},
                              DUMMY_DEVICE)
    assert body["reqBody"] == {"cellNum": "13800138000"}
    assert body["xk"] == DUMMY_XK
    assert body["prov"] == "591"
    # 设备指纹必须进 body：实测留空会被网关 403/断连
    assert body["imei"] == DUMMY_DEVICE["imei"]
    assert body["cid"] == DUMMY_DEVICE["cid"]
    assert body["sn"] == "iPhone11,6"


def test_refresh_requires_xk_without_network():
    cfg = {"phone": "13800138000", "app_token": "JSESSIONID=x; UID=y", "xk": ""}
    result = refresh_app_session(cfg)
    assert result["ok"] is False
    assert "xk" in result["msg"]


def test_refresh_requires_device_profile_without_network():
    cfg = {"phone": "13800138000", "app_token": "JSESSIONID=x; UID=y", "xk": DUMMY_XK}
    result = refresh_app_session(cfg)
    assert result["ok"] is False and result["status"] == 0
    assert "设备指纹" in result["msg"]


def test_device_profile_roundtrip_keeps_ua(tmp_path, monkeypatch):
    path = tmp_path / "_device.json"
    path.write_text(json.dumps(DUMMY_DEVICE), encoding="utf-8")
    monkeypatch.setattr(cmcc_session, "DEVICE_FILE", path)
    prof = load_device_profile({"phone": "13800138000"})
    assert prof["cid"] == DUMMY_DEVICE["cid"]
    # ua 必须随指纹一起回来，否则请求会被网关直接断连
    assert prof["ua"].startswith("ChinaMobile/12.5.9")


def test_device_profile_rejects_incomplete():
    assert device_profile_from_dict({"sn": "x", "imei": ""}) == {}
    full = device_profile_from_dict(DUMMY_DEVICE, DUMMY_DEVICE["ua"])
    assert full["ua"] == DUMMY_DEVICE["ua"]


def test_decrypt_req_body_roundtrip():
    plain = json.dumps({"sn": "iPhone11,6", "reqBody": {"ssk": "x"}},
                       ensure_ascii=False, separators=(",", ":"))
    assert decrypt_req_body(aes_cbc_b64(plain))["sn"] == "iPhone11,6"
    assert decrypt_req_body("not-base64!") == {}


def test_har_import_extracts_xk_and_device():
    token = aes_cbc_b64(f"{DUMMY_XK}_{REFRESH_PATH}_1796811352905_27673138")
    app_body = aes_cbc_b64(json.dumps(DUMMY_DEVICE, ensure_ascii=False,
                                      separators=(",", ":")))
    har = {
        "log": {
            "entries": [
                {
                    "startedDateTime": "2026-12-09T18:15:29.905Z",
                    "request": {
                        "url": "https://client.app.coc.10086.cn/biz-orange/DN/refreshSession",
                        "headers": [{"name": "x-token", "value": token}],
                    },
                },
                {
                    "startedDateTime": "2026-12-09T18:15:30.000Z",
                    "request": {
                        "url": "https://client.app.coc.10086.cn/biz-orange/MPCA/applet",
                        "headers": [
                            {"name": "x-qen", "value": "2"},
                            {"name": "user-agent", "value": DUMMY_DEVICE["ua"]},
                        ],
                        "postData": {"text": app_body},
                    },
                },
            ]
        }
    }
    parsed = parse_har_text(json.dumps(har))
    assert parsed["xk"] == DUMMY_XK
    assert parsed["device"]["cid"] == DUMMY_DEVICE["cid"]
    assert parsed["device"]["ua"] == DUMMY_DEVICE["ua"]


def test_md5_is_hex():
    assert len(md5_hex("abc")) == 32


def _run_app_keepalive(monkeypatch, tmp_path, cfg):
    """跑一次 run_all --app-keepalive，返回 (run_all 模块, 推送记录)。"""
    conf = tmp_path / "13800138000.json"
    conf.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(run_all, "account_configs", lambda _dir: [conf])
    monkeypatch.setattr(run_all, "load_json", lambda _p: dict(cfg))
    monkeypatch.setattr(run_all, "load_policy", lambda: {})
    # 版本守卫：测试不依赖当前解释器是否真的 3.12
    monkeypatch.setattr(run_all.ssl, "OP_LEGACY_SERVER_CONNECT", 1, raising=False)
    notified = []

    def record(*args, **kwargs):
        notified.append((args, kwargs))

    for name in ("notify", "notify_once", "notify_credentials"):
        monkeypatch.setattr(run_all, name, record)
    monkeypatch.setattr(sys, "argv", ["run_all.py", "--app-keepalive"])
    return notified


def test_app_keepalive_exits_zero_silently_without_xk(tmp_path, monkeypatch):
    """没有可续期账号（缺 xk）时退出码 0，且不发送任何通知。"""
    notified = _run_app_keepalive(monkeypatch, tmp_path, {"phone": "13800138000"})
    called = []
    monkeypatch.setattr(cmcc_session, "refresh_app_session",
                        lambda cfg, **kw: called.append(cfg) or {"ok": True})
    assert run_all.main() == 0
    assert called == []
    assert notified == []


def test_app_keepalive_expired_session_is_log_only(tmp_path, monkeypatch):
    """会话已失效只写日志、退出码 0、不推送（每 15 分钟也不会刷屏）。"""
    notified = _run_app_keepalive(
        monkeypatch, tmp_path,
        {"phone": "13800138000", "xk": DUMMY_XK, "app_token": "JSESSIONID=x; UID=y"})
    monkeypatch.setattr(cmcc_session, "refresh_app_session",
                        lambda cfg, **kw: {"ok": False, "msg": "APP登录状态已过期",
                                           "status": 200})
    assert run_all.main() == 0
    assert notified == []
