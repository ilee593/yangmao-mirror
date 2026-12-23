# -*- coding: utf-8 -*-
"""控制台短信登录动作（sms_send / sms_login）与 raw_accounts 设备元数据。

纯离线：cmcc_sms_login 的四个入口全部 mock，不发任何网络请求；
配置写在 tmp_path 下，不碰真实 configs/。号码只用合成号。
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离真实全局配置（见 tests/_guard.py）
import cmcc_sms_login as S  # noqa: E402
import dashboard  # noqa: E402

PHONE = "13800001234"
PHONE2 = "13900005678"
XK_A = "a" * 72
XK_B = "b" * 72
CODE = "123456"
NEW_TOKEN = "JSESSIONID=new-session; UID=mhrzxx; ticketID=POD9; Secure"
NEW_BEARER = "9f0d1c2b-1111-2222-3333-444455556666"


def _device(imei="A1C862F4CC5F41BCA26D692E5218C1D", sn="iPhone11,6"):
    return {"sn": sn, "imei": imei, "cid": "c" * 64,
            "ctid": imei + "E", "ak": "F5AA34B89513F0D087CA0EF11A3277469DC74905",
            "t": "736d0e77311dec8256290a15b9bb22f7", "sp": "1242x2688", "sb": "apple",
            "sv": "18.7.9", "nt": "3", "en": "0", "xc": "B2000",
            "ua": "ChinaMobile/12.5.9 (iPhone; iOS 18.7.9; Scale/3.00)"}


def _write(p: Path, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


class _Env:
    """把控制台的数据根、gui_data、stats 写入全部指到临时目录。"""

    def __init__(self, root: Path):
        self.root = root
        self.data = root / "gui_data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.stats = []
        self.json_writes = []

    def install(self, monkeypatch):
        monkeypatch.setattr(dashboard, "_data_root", lambda: self.root)
        monkeypatch.setattr(dashboard, "_data_dir", lambda: self.data)
        monkeypatch.setattr(dashboard, "update_stats",
                            lambda key, **kw: self.stats.append((key, kw)))
        monkeypatch.setattr(dashboard, "update_json",
                            lambda path, mutate, default=None, indent=1:
                            self.json_writes.append(str(path)) or mutate(default or {}))
        monkeypatch.setattr(dashboard, "_SMS_SEND_LAST", {})
        return self


@pytest.fixture
def env(tmp_path, monkeypatch):
    return _Env(tmp_path).install(monkeypatch)


def _account(env, name="3239.json", phone=PHONE, xk=XK_A, device=None, **extra):
    cfg = {"phone": phone, "xk": xk, "app_token": "JSESSIONID=old; UID=x",
           "device": _device() if device is None else device}
    cfg.update(extra)
    return _write(env.root / "configs" / name, cfg)


def _fj(env, name="3239.json", phone=PHONE):
    return _write(env.root / "configs_fj" / name,
                  {"phone": phone, "bearer_token": "old-bearer",
                   "referer": "https://wap.fj.10086.cn/"})


# ====================================================================== sms_send

def test_sms_send_success(env, monkeypatch):
    _account(env)
    calls = []

    def fake_send(cfg, phone=None, **kw):
        calls.append((cfg, phone))
        return {"ok": True, "msg": "success", "status": 200}

    monkeypatch.setattr(S, "send_sms_code", fake_send)
    r = dashboard.do_action({"action": "sms_send", "config": "3239.json"})
    assert r["ok"] is True and "验证码" in r["msg"]
    assert r["status"] == 200
    assert len(calls) == 1
    cfg, phone = calls[0]
    assert phone == PHONE and cfg["xk"] == XK_A


def test_sms_send_failure_returns_err(env, monkeypatch):
    _account(env)
    monkeypatch.setattr(S, "send_sms_code",
                        lambda cfg, phone=None, **kw: {"ok": False, "msg": "FAILED", "status": 200})
    r = dashboard.do_action({"action": "sms_send", "config": "3239.json"})
    assert r["ok"] is False and "FAILED" in r["err"]


def test_sms_send_module_exception_does_not_raise(env, monkeypatch):
    _account(env)

    def boom(cfg, phone=None, **kw):
        raise RuntimeError("network down")

    monkeypatch.setattr(S, "send_sms_code", boom)
    r = dashboard.do_action({"action": "sms_send", "config": "3239.json"})
    assert r["ok"] is False and "RuntimeError" in r["err"]


def test_sms_send_cooldown_blocks_repeat(env, monkeypatch):
    _account(env)
    calls = []
    monkeypatch.setattr(S, "send_sms_code",
                        lambda cfg, phone=None, **kw: calls.append(1) or {"ok": True, "msg": "ok"})
    clock = {"t": 1000.0}
    monkeypatch.setattr(dashboard, "_sms_now", lambda: clock["t"])

    assert dashboard.do_action({"action": "sms_send", "config": "3239.json"})["ok"] is True
    blocked = dashboard.do_action({"action": "sms_send", "config": "3239.json"})
    assert blocked["ok"] is False and "频繁" in blocked["err"]
    assert len(calls) == 1                      # 冷却期内不重复打接口

    clock["t"] += dashboard.SMS_SEND_COOLDOWN_SECONDS + 1
    assert dashboard.do_action({"action": "sms_send", "config": "3239.json"})["ok"] is True
    assert len(calls) == 2


def test_sms_send_cooldown_is_per_config(env, monkeypatch):
    _account(env, "3239.json")
    _account(env, "8000.json", phone=PHONE2)
    monkeypatch.setattr(S, "send_sms_code", lambda cfg, phone=None, **kw: {"ok": True, "msg": "ok"})
    monkeypatch.setattr(dashboard, "_sms_now", lambda: 1000.0)
    assert dashboard.do_action({"action": "sms_send", "config": "3239.json"})["ok"] is True
    assert dashboard.do_action({"action": "sms_send", "config": "8000.json"})["ok"] is True


@pytest.mark.parametrize("name", [
    "../config.json", "../../etc/passwd", "..\\config.json", "configs/3239.json",
    "sub/3239.json", "3239.txt", ".hidden.json", "", None, "missing.json",
])
def test_sms_send_rejects_bad_config(env, monkeypatch, name):
    _account(env)
    calls = []
    monkeypatch.setattr(S, "send_sms_code", lambda *a, **k: calls.append(1) or {"ok": True})
    r = dashboard.do_action({"action": "sms_send", "config": name})
    assert r["ok"] is False and "configs" in r["err"]
    assert calls == []                          # 非法配置一律不碰模块


@pytest.mark.parametrize("missing,word", [
    ("phone", "手机号"), ("xk", "xk"), ("device", "设备指纹"),
])
def test_sms_send_requires_phone_xk_device(env, monkeypatch, missing, word):
    cfg = {"phone": PHONE, "xk": XK_A, "app_token": "t", "device": _device()}
    cfg.pop(missing)
    _write(env.root / "configs" / "3239.json", cfg)
    calls = []
    monkeypatch.setattr(S, "send_sms_code", lambda *a, **k: calls.append(1) or {"ok": True})
    r = dashboard.do_action({"action": "sms_send", "config": "3239.json"})
    assert r["ok"] is False and word in r["err"]
    assert calls == []


def test_unknown_action_unchanged(env):
    assert dashboard.do_action({"action": "nope"}) == {"ok": False, "err": "未知动作 nope"}


# ===================================================================== sms_login

def _mock_login_chain(monkeypatch, calls, *, login=None, bass=None, saved=None, saved2=None):
    def fake_login(cfg, phone, code, **kw):
        calls.append(("sms_login", phone, code))
        return login if login is not None else {"ok": True, "msg": "SUCCESS", "status": 200,
                                                "app_token": NEW_TOKEN}

    def fake_bass(cfg, phone, token, **kw):
        calls.append(("fetch_bass_bearer", phone, token))
        return bass if bass is not None else {"ok": True, "msg": "SUCCESS",
                                              "bearer_token": NEW_BEARER}

    def fake_save(path, token, phone, **kw):
        calls.append(("save_app_token", Path(path).name, token, phone))
        return saved if saved is not None else {"ok": True, "msg": "SUCCESS", "backup": "bak"}

    def fake_save_bass(path, bearer, phone, **kw):
        calls.append(("save_bass_bearer", Path(path).name, bearer, phone, kw.get("verify")))
        return saved2 if saved2 is not None else {"ok": True, "msg": "SUCCESS"}

    monkeypatch.setattr(S, "sms_login", fake_login)
    monkeypatch.setattr(S, "fetch_bass_bearer", fake_bass)
    monkeypatch.setattr(S, "save_app_token", fake_save)
    monkeypatch.setattr(S, "save_bass_bearer", fake_save_bass)


def test_sms_login_success_order_and_no_leak(env, monkeypatch):
    _account(env)
    _fj(env)
    calls = []
    _mock_login_chain(monkeypatch, calls)

    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is True, r
    assert [c[0] for c in calls] == ["sms_login", "fetch_bass_bearer",
                                      "save_app_token", "save_bass_bearer"]
    # 先换 BASS 再写盘：换票必须在 save_app_token 之前
    assert calls.index(("fetch_bass_bearer", PHONE, NEW_TOKEN)) < \
        next(i for i, c in enumerate(calls) if c[0] == "save_app_token")
    assert calls[3] == ("save_bass_bearer", "3239.json", NEW_BEARER, PHONE, True)
    text = json.dumps(r, ensure_ascii=False)
    for secret in (NEW_TOKEN, NEW_BEARER, CODE):
        assert secret not in text
    assert "已更新全国票据" in r["msg"] and "福建 BASS" in r["msg"]
    # 死票标记清掉 + stats 标回 ok（全国 + 福建）
    assert any("dead_tokens.json" in p for p in env.json_writes)
    stats = dict(env.stats)
    assert set(stats) == {"qwhdhub:3239", "BASS:3239"}
    assert stats["qwhdhub:3239"]["token_qwhd"] == "ok" and stats["qwhdhub:3239"]["token_qwhd_at"]
    assert stats["BASS:3239"]["token_bass"] == "ok"


def test_sms_login_app_token_save_failure_is_fatal(env, monkeypatch):
    _account(env)
    _fj(env)
    calls = []
    _mock_login_chain(monkeypatch, calls, saved={"ok": False, "msg": "请重新登录"})

    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is False and "请重新登录" in r["err"]
    assert NEW_TOKEN not in json.dumps(r, ensure_ascii=False)
    assert not any(c[0] == "save_bass_bearer" for c in calls)
    assert env.stats == [] and env.json_writes == []      # 没落盘就不该动死票/stats


def test_sms_login_app_token_save_raises_is_fatal(env, monkeypatch):
    _account(env)
    calls = []

    def boom(path, token, phone, **kw):
        calls.append("save_app_token")
        raise OSError("disk full")

    _mock_login_chain(monkeypatch, calls)
    monkeypatch.setattr(S, "save_app_token", boom)
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is False and "OSError" in r["err"]
    assert NEW_TOKEN not in json.dumps(r, ensure_ascii=False)


def test_sms_login_bass_failure_keeps_success(env, monkeypatch):
    _account(env)
    _fj(env)
    calls = []
    _mock_login_chain(monkeypatch, calls,
                      bass={"ok": False, "msg": "窗口已关闭", "bearer_token": ""})
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is True
    assert [c[0] for c in calls] == ["sms_login", "fetch_bass_bearer", "save_app_token"]
    assert "需重新登录" in r["msg"] and "全国票据已可用" in r["msg"]
    assert NEW_TOKEN not in json.dumps(r, ensure_ascii=False)


def test_sms_login_bass_save_failure_keeps_success(env, monkeypatch):
    _account(env)
    _fj(env)
    calls = []
    _mock_login_chain(monkeypatch, calls, saved2={"ok": False, "msg": "验票失败"})
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is True and "福建 BASS 未写入" in r["msg"]
    assert NEW_BEARER not in json.dumps(r, ensure_ascii=False)


def test_sms_login_skips_bass_save_without_matching_fj(env, monkeypatch):
    _account(env)
    _fj(env, phone=PHONE2)                    # 同名但手机号对不上
    calls = []
    _mock_login_chain(monkeypatch, calls)
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is True
    assert not any(c[0] == "save_bass_bearer" for c in calls)
    assert "未找到手机号匹配的福建配置" in r["msg"]


def test_sms_login_without_fj_config(env, monkeypatch):
    _account(env)
    calls = []
    _mock_login_chain(monkeypatch, calls)
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is True
    assert not any(c[0] == "save_bass_bearer" for c in calls)


def test_sms_login_login_failure(env, monkeypatch):
    _account(env)
    calls = []
    _mock_login_chain(monkeypatch, calls,
                      login={"ok": False, "msg": "验证码错误", "app_token": ""})
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is False and "验证码错误" in r["err"]
    assert len(calls) == 1


@pytest.mark.parametrize("code", ["", "123", "123456789", "12a456", "12 456", None])
def test_sms_login_rejects_bad_code_without_module_call(env, monkeypatch, code):
    _account(env)
    calls = []
    _mock_login_chain(monkeypatch, calls)
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": code})
    assert r["ok"] is False and "4~8" in r["err"]
    assert calls == []


def test_sms_login_rejects_bad_config(env, monkeypatch):
    _account(env)
    calls = []
    _mock_login_chain(monkeypatch, calls)
    r = dashboard.do_action({"action": "sms_login", "config": "../config.json", "code": CODE})
    assert r["ok"] is False and "configs" in r["err"]
    assert calls == []


def test_sms_login_accepts_code_with_surrounding_space(env, monkeypatch):
    """粘贴进来的验证码带首尾空白也要能用（只在内存里 strip）。"""
    _account(env)
    calls = []
    _mock_login_chain(monkeypatch, calls)
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json",
                             "code": f"  {CODE} "})
    assert r["ok"] is True
    assert calls[0] == ("sms_login", PHONE, CODE)


def test_sms_login_masks_token_echoed_in_message(env, monkeypatch):
    """模块文案里若回显了票据，返回给前端前必须抹掉。"""
    _account(env)
    calls = []
    _mock_login_chain(monkeypatch, calls,
                      login={"ok": True, "msg": f"SUCCESS {NEW_TOKEN}", "app_token": NEW_TOKEN},
                      saved={"ok": False, "msg": f"refreshSession 失败：{NEW_TOKEN}"})
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is False
    assert NEW_TOKEN not in json.dumps(r, ensure_ascii=False)
    assert "***" in r["err"]


# ====================================================================== raw_accounts

def test_raw_accounts_device_group_and_xk_sharing(tmp_path, monkeypatch):
    dev = _device()
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs_fj").mkdir()
    # 3239 / 4167 共用同一台设备、同一个 xk
    _write(tmp_path / "configs" / "3239.json",
           {"phone": PHONE, "xk": XK_A, "app_token": "t", "device": dict(dev)})
    _write(tmp_path / "configs" / "4167.json",
           {"phone": PHONE2, "xk": XK_A, "app_token": "t", "device": dict(dev)})
    # 8000 独立设备、独立 xk
    other = _device(imei="B" * 32, sn="iPhone18,2")
    _write(tmp_path / "configs" / "8000.json",
           {"phone": PHONE2, "xk": XK_B, "app_token": "t", "device": other})
    # 福建配置没有 device / xk
    _write(tmp_path / "configs_fj" / "3239.json", {"phone": PHONE, "bearer_token": "b"})
    monkeypatch.setattr(dashboard, "_data_root", lambda: tmp_path)

    rows = {(a["plat"], a["key"]): a for a in dashboard.scan_accounts()}
    a, b, c = rows[("qwhdhub", "3239")], rows[("qwhdhub", "4167")], rows[("qwhdhub", "8000")]
    fj = rows[("BASS", "3239")]

    assert a["device_group"] and a["device_group"] == b["device_group"]
    assert a["device_group"] != c["device_group"]
    assert len(a["device_group"]) <= 10
    assert a["device_model"] == "iPhone11,6" and c["device_model"] == "iPhone18,2"
    assert a["xk_shared_with"] == ["4167"] and b["xk_shared_with"] == ["3239"]
    assert c["xk_shared_with"] == []
    assert fj["device_group"] == "" and fj["device_model"] == "" and fj["xk_shared_with"] == []

    blob = json.dumps(list(rows.values()), ensure_ascii=False)
    for secret in (XK_A, XK_B, dev["imei"], dev["cid"], dev["ctid"], other["imei"], "JSESSIONID"):
        assert secret not in blob


def test_device_model_refuses_hex_identifier():
    assert dashboard._device_model({"sn": "A1C862F4CC5F41BCA26D692E5218C1D"}) == ""
    assert dashboard._device_model({"sn": "iPhone11,6"}) == "iPhone11,6"
    assert dashboard._device_model({"sn": "junk;drop table"}) == ""
    assert dashboard._device_model(None) == ""
    assert dashboard._device_group({}) == "" and dashboard._device_group(None) == ""


def test_device_group_ignores_unrelated_device_fields():
    """ak / ua 变了不算换设备：分组只看 sn/imei/cid/ctid。"""
    d1 = _device()
    d2 = dict(d1, ak="OTHER", ua="other-ua", sv="1.2.3")
    assert dashboard._device_group(d1) == dashboard._device_group(d2)

def test_sms_login_success_returns_structured_flags(env, monkeypatch):
    """v3 前端按 app_ok/bass_ok/partial/kicked 渲染双出成功/部分成功。"""
    _account(env)
    _fj(env)
    calls = []
    _mock_login_chain(monkeypatch, calls)
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is True and r["app_ok"] is True
    assert r["bass_ok"] is True and r["partial"] is False
    assert r["kicked"] == []


def test_sms_login_partial_success_and_shared_device_kicked(env, monkeypatch):
    _account(env, "3239.json", phone=PHONE)
    _account(env, "4167.json", phone=PHONE2)      # 同设备同 xk
    _fj(env, "3239.json", phone=PHONE)
    calls = []
    _mock_login_chain(monkeypatch, calls,
                      bass={"ok": False, "msg": "窗口已关闭", "bearer_token": ""})
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is True and r["app_ok"] is True
    assert r["bass_ok"] is False and r["partial"] is True
    assert r["kicked"] == [PHONE2]
    assert NEW_TOKEN not in json.dumps(r, ensure_ascii=False)


def test_sms_login_without_bass_config_is_not_partial(env, monkeypatch):
    _account(env)
    calls = []
    _mock_login_chain(monkeypatch, calls)
    r = dashboard.do_action({"action": "sms_login", "config": "3239.json", "code": CODE})
    assert r["ok"] is True and r["app_ok"] is True
    assert r["bass_ok"] is False and r["partial"] is False

