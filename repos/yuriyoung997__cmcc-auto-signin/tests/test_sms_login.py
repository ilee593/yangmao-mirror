# -*- coding: utf-8 -*-
"""短信验证码登录 + BASS 换票模块的离线测试（不联网、不落真实验证码）。"""
import base64
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离真实全局配置（见 tests/_guard.py）
import cmcc_sms_login as S  # noqa: E402
import har_import  # noqa: E402

DUMMY_XK = "b" * 72
DUMMY_DEVICE = {
    "sn": "iPhone11,6", "imei": "A1C862F4CC5F41BCA26D692E5218C1D",
    "cid": "c" * 64, "ctid": "A1C862F4CC5F41BCA26D692E5218C1DE",
    "ak": "F5AA34B89513F0D087CA0EF11A3277469DC74905",
    "t": "736d0e77311dec8256290a15b9bb22f7",
    "sp": "1242x2688", "sb": "apple", "sv": "18.7.9", "nt": "3",
    "en": "0", "xc": "B2000", "ua": "ChinaMobile/12.5.9 (iPhone; iOS 18.7.9; Scale/3.00)",
}
PHONE = "13800001234"


def _cfg():
    return {"phone": PHONE, "xk": DUMMY_XK, "device": dict(DUMMY_DEVICE),
            "province_code": "591", "city_code": "0596", "app_version_code": "12.5.9"}


class _Resp:
    status_code = 200

    def __init__(self, headers=None, payload=None, text=""):
        self.headers = headers or {}
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


# ---------------------------------------------------------------- 手机号加密

def test_encrypt_phone_rsa_ciphertext_shape():
    now = time.mktime((2026, 12, 23, 15, 2, 21, 0, 0, -1))
    enc = S.encrypt_phone(PHONE, now=now)
    assert len(enc) == 172
    raw = base64.b64decode(enc)
    assert len(raw) == 128
    n = int(S.RSA_N_HEX, 16)
    assert n.bit_length() == 1024
    assert S.RSA_E == 65537
    assert int.from_bytes(raw, "big") < n
    # 明文含手机号与时间戳，换时间会加密出不同结果（RSA PKCS#1 随机填充）
    assert S.encrypt_phone(PHONE, now=now) != S.encrypt_phone(PHONE, now=now + 1)


def test_encrypt_phone_rejects_bad_phone():
    with pytest.raises(ValueError):
        S.encrypt_phone("1380013800")


def test_build_login_reqbody_shape():
    now = time.mktime((2026, 12, 23, 15, 2, 21, 0, 0, -1))
    body = S.build_login_reqbody(_cfg(), PHONE, "123456", now=now)
    assert set(body) == {"cellNum", "verifyCode", "imei", "sendSmsFlag"}
    assert len(body["cellNum"]) == 172
    assert body["verifyCode"] == "123456"
    assert body["imei"] == DUMMY_DEVICE["imei"]


def test_build_login_reqbody_rejects_bad_code_and_missing_device():
    with pytest.raises(ValueError):
        S.build_login_reqbody(_cfg(), PHONE, "abc")
    bad = _cfg()
    bad["device"] = {}
    with pytest.raises(ValueError):
        S.build_login_reqbody(bad, PHONE, "123456")


# ---------------------------------------------------------------- 请求构造

def test_top_body_uses_account_device_and_no_ua():
    body = S._top_body(_cfg(), DUMMY_DEVICE)
    assert body["imei"] == DUMMY_DEVICE["imei"]
    assert body["prov"] == "591" and body["city"] == "0596"
    assert body["xk"] == DUMMY_XK
    assert "ua" not in body


def test_send_sms_code_posts_plain_phone(monkeypatch):
    calls = []

    def fake_post(path, body, cfg, device, **kw):
        calls.append((path, body, kw))
        return 200, {"retDesc": "SUCCESS"}, _Resp()

    monkeypatch.setattr(S, "_post_coc", fake_post)
    res = S.send_sms_code(_cfg())
    assert res["ok"] is True
    path, body, _ = calls[0]
    assert path == S.SEND_PATH
    assert body["reqBody"] == {"cellNum": PHONE}
    assert body["imei"] == DUMMY_DEVICE["imei"]


def test_send_sms_code_accepts_lowercase_success(monkeypatch):
    monkeypatch.setattr(S, "_post_coc",
                        lambda *a, **k: (200, {"retDesc": "success"}, _Resp(text="success")))
    assert S.send_sms_code(_cfg())["ok"] is True


def test_send_sms_code_rejects_failure_response(monkeypatch):
    monkeypatch.setattr(S, "_post_coc",
                        lambda *a, **k: (200, {"retDesc": "FAILED"}, _Resp(text="FAILED")))
    assert S.send_sms_code(_cfg())["ok"] is False


def test_send_sms_code_business_failure():
    res = S.send_sms_code(_cfg(), "123")
    assert res["ok"] is False and "手机号" in res["msg"]
    bad = _cfg()
    bad["xk"] = ""
    assert S.send_sms_code(bad)["ok"] is False


def test_sms_login_success_without_leaking_code(monkeypatch, caplog):
    cookie = "JSESSIONID=abc-123; UID=mhrzxx; Comment=SessionServer-unity; ticketID=POD9; Secure"
    seen = {}

    def fake_post(path, body, cfg, device, **kw):
        seen["path"] = path
        seen["body"] = body
        return 200, {"retDesc": "SUCCESS"}, _Resp({"Set-Cookie": cookie})

    monkeypatch.setattr(S, "_post_coc", fake_post)
    res = S.sms_login(_cfg(), PHONE, "654321")
    assert res["ok"] is True and res["app_token"] == cookie
    assert seen["path"] == S.LOGIN_PATH
    rb = seen["body"]["reqBody"]
    assert rb["verifyCode"] == "654321" and len(rb["cellNum"]) == 172
    assert "654321" not in str(res)
    assert caplog.text == ""


def test_sms_login_success_without_cookie_is_failure(monkeypatch):
    monkeypatch.setattr(S, "_post_coc",
                        lambda *a, **k: (200, {"retDesc": "SUCCESS"}, _Resp()))
    res = S.sms_login(_cfg(), PHONE, "654321")
    assert res["ok"] is False and "Set-Cookie" in res["msg"]


def test_sms_login_http_error(monkeypatch):
    monkeypatch.setattr(S, "_post_coc",
                        lambda *a, **k: (403, {"retDesc": "denied"}, _Resp()))
    res = S.sms_login(_cfg(), PHONE, "654321")
    assert res["ok"] is False and "denied" in res["msg"]


# ---------------------------------------------------------------- BASS 换票

def test_fetch_bass_bearer_full_chain(monkeypatch):
    posts = []

    def fake_signed(cfg, path, req_body, **kw):
        posts.append((path, dict(req_body), kw["phone"]))
        if path == S.OPENID_PATH:
            assert req_body == {"cellNum": PHONE, "appId": S.BASS_APP_ID}
            return {"ok": True, "msg": "SUCCESS", "retDesc": "SUCCESS",
                    "rspBody": {"openId": "oid-123"}}
        assert path == S.BIGNET_PATH
        assert req_body["cellNum"] == PHONE
        return {"ok": True, "msg": "SUCCESS", "retDesc": "SUCCESS",
                "rspBody": {"token": "ssotoken"}}

    class FakeSession:
        trust_env = False

        def post(self, url, json=None, timeout=None, headers=None):
            posts.append(("bass_login", json, headers.get("User-Agent")))
            assert url == S.BASS_LOGIN_URL
            assert json["openId"] == "oid-123" and json["token"] == "ssotoken"
            return _Resp(payload={"code": "0000", "success": True,
                                  "data": {"token": "z" * 36}})

    monkeypatch.setattr(S, "_signed_post", fake_signed)
    monkeypatch.setattr(S.requests, "Session", FakeSession)
    res = S.fetch_bass_bearer(_cfg(), PHONE, "JSESSIONID=abc; UID=x")
    assert res["ok"] is True and res["bearer_token"] == "z" * 36
    assert [p[0] for p in posts] == [S.OPENID_PATH, S.BIGNET_PATH, "bass_login"]


def test_fetch_bass_bearer_reports_closed_window(monkeypatch):
    def fake_signed(cfg, path, req_body, **kw):
        if path == S.OPENID_PATH:
            return {"ok": True, "rspBody": {"openId": "oid"}}
        return {"ok": False, "msg": "尊敬的用户，由于一段时间内您未进行任何操作，"
                                   "为保证账号安全，请重新登录"}

    monkeypatch.setattr(S, "_signed_post", fake_signed)
    res = S.fetch_bass_bearer(_cfg(), PHONE, "JSESSIONID=abc; UID=x")
    assert res["ok"] is False and "getBigNetToken" in res["msg"]


# ---------------------------------------------------------------- 验票与写入

def _acct(tmp_path):
    p = tmp_path / "3239.json"
    p.write_text(json.dumps({
        "phone": PHONE, "xk": DUMMY_XK, "app_token": "JSESSIONID=old; UID=x",
        "device": dict(DUMMY_DEVICE), "province_code": "591",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def test_save_app_token_verifies_then_updates_with_backup(tmp_path, monkeypatch):
    p = _acct(tmp_path)
    monkeypatch.setattr(S, "refresh_app_session",
                        lambda cfg, **kw: {"ok": cfg["app_token"].startswith("JSESSIONID=new"),
                                           "msg": "SUCCESS"})
    res = S.save_app_token(p, "JSESSIONID=new; UID=y; ticketID=POD9", PHONE)
    assert res["ok"] is True
    saved = json.loads(p.read_text(encoding="utf-8"))
    assert saved["app_token"] == "JSESSIONID=new; UID=y; ticketID=POD9"
    assert saved["xk"] == DUMMY_XK and saved["device"]["imei"] == DUMMY_DEVICE["imei"]
    assert Path(res["backup"]).exists()
    old = json.loads(Path(res["backup"]).read_text(encoding="utf-8"))
    assert old["app_token"] == "JSESSIONID=old; UID=x"


def test_save_app_token_refuses_failed_verify_and_phone_mismatch(tmp_path, monkeypatch):
    p = _acct(tmp_path)
    original = p.read_text(encoding="utf-8")
    monkeypatch.setattr(S, "refresh_app_session",
                        lambda cfg, **kw: {"ok": False, "msg": "请重新登录"})
    res = S.save_app_token(p, "JSESSIONID=bad; UID=y", PHONE)
    assert res["ok"] is False and p.read_text(encoding="utf-8") == original
    with pytest.raises(ValueError):
        S.save_app_token(p, "JSESSIONID=new; UID=y", "13800008000")
    with pytest.raises(FileNotFoundError):
        S.save_app_token(tmp_path / "missing.json", "JSESSIONID=new; UID=y", PHONE)


def test_verify_bass_bearer_checks_masked_phone(monkeypatch):
    monkeypatch.setattr(har_import, "_masked_phone_of_bearer",
                        lambda tok, timeout=12: "138****1234")
    monkeypatch.setattr(har_import, "_verify_bass", lambda cfg: None)
    assert S.verify_bass_bearer("tok", PHONE)["ok"] is True
    assert S.verify_bass_bearer("tok", "13800008000")["ok"] is False
    monkeypatch.setattr(har_import, "_masked_phone_of_bearer",
                        lambda tok, timeout=12: "")
    assert S.verify_bass_bearer("tok", PHONE)["ok"] is False


def test_save_bass_bearer_verifies_then_updates(tmp_path, monkeypatch):
    p = tmp_path / "3239_bass.json"
    p.write_text(json.dumps({"phone": PHONE, "bearer_token": "old",
                             "referer": "https://wap.fj.10086.cn/"},
                            ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(S, "verify_bass_bearer",
                        lambda tok, phone, **kw: {"ok": True, "msg": "SUCCESS"})
    res = S.save_bass_bearer(p, "n" * 36, PHONE)
    assert res["ok"] is True
    saved = json.loads(p.read_text(encoding="utf-8"))
    assert saved["bearer_token"] == "n" * 36 and saved["referer"] == "https://wap.fj.10086.cn/"
    assert Path(res["backup"]).exists()

    original = p.read_text(encoding="utf-8")
    monkeypatch.setattr(S, "verify_bass_bearer",
                        lambda tok, phone, **kw: {"ok": False, "msg": "验票失败"})
    res2 = S.save_bass_bearer(p, "m" * 36, PHONE)
    assert res2["ok"] is False and p.read_text(encoding="utf-8") == original


# ---------------------------------------------------------------- CLI

def test_cli_send_only_uses_module_and_does_not_print_phone(tmp_path, monkeypatch, capsys):
    p = _acct(tmp_path)
    captured = []

    def fake_send(cfg, phone=None, **kw):
        captured.append(phone or cfg.get("phone"))
        return {"ok": True, "msg": "SUCCESS", "status": 200}

    monkeypatch.setattr(S, "send_sms_code", fake_send)
    assert S.main(["--config", str(p), "--send"]) == 0
    out = capsys.readouterr().out
    assert captured == [PHONE]
    assert PHONE not in out and "138****1234" in out


def test_cli_rejects_bad_phone(tmp_path):
    p = _acct(tmp_path)
    assert S.main(["--config", str(p), "--phone", "12345", "--send"]) == 2
