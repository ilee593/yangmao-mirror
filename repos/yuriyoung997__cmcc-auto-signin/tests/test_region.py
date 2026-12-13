# -*- coding: utf-8 -*-
"""号码地区识别：编码清洗、抓包取地区、登录响应取地区、地市活动门槛、控制台展示。

纯离线：不触网，所有配置写在临时目录；号码都是 138 开头的合成号。
"""
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import region  # noqa: E402

PHONE = "13800001234"
PHONE2 = "13800008000"


# ---------------------------------------------------------------- 编码与展示

def test_label_and_normalize():
    assert region.label("591", "0596") == "福建·漳州"
    assert region.label("731", "") == "湖南"
    assert region.label("731", "0731") == "湖南·0731"       # 名字只收了福建九市，其它显示区号
    assert region.label("999", "0999") == "省份 999·0999"
    assert region.label("", "0596") == "未识别"             # 地市脱离省份不算数
    assert region.label("59x", "0596") == "未识别"
    assert region.normalize(" 591 ", "596") == ("591", "")    # 地市必须带 0，不猜
    assert region.of_config({"province_code": 591, "city_code": "0596"}) == ("591", "0596")
    assert region.of_config(SimpleNamespace()) == ("", "")


def test_gate_by_registry():
    zz = {"province_code": "591", "city_code": "0596"}
    xm = {"province_code": "591", "city_code": "0592"}
    hn = {"province_code": "731", "city_code": "0731"}
    ok, why = region.gate("zhangzhou", zz)
    assert ok and why == "福建·漳州"
    ok, why = region.gate("zhangzhou", xm)
    assert not ok and "福建·厦门" in why and "漳州" in why
    assert region.gate("zhangzhou", {"province_code": "731"})[0] is False   # 省都不对，不等地市
    assert region.gate("bass", xm)[0] and not region.gate("bass", hn)[0]
    assert region.gate("qwhd", hn)[0]                                       # 全国活动谁都跑
    assert region.gate("not-registered", hn)[0]                             # 没登记的当全国，老功能照旧
    # 没识别不拦：交给服务端判，但要说清楚
    for aid in ("zhangzhou", "bass"):
        ok, why = region.gate(aid, {})
        assert ok and "未识别" in why
    assert region.gate("zhangzhou", {"province_code": "591"})[0]            # 只知道省、不知道市：照跑


def test_registry_scopes():
    assert region.scope_label("qwhd") == "全国"
    assert region.scope_label("bass") == "福建"
    assert region.scope_label("zhangzhou") == "福建·漳州"
    assert region.regional_for("591", "0596") == [
        "bass", "cut", "fjclock", "luck", "xxl", "xunbao", "zhangzhou"]
    assert "zhangzhou" not in region.regional_for("591", "0592")
    assert region.regional_for("731", "0731") == []
    assert region.regional_for("", "") == []


def test_every_platform_is_registered():
    """run_all 的每个平台都要在登记表里写明面向哪里，避免新活动漏登记。"""
    import run_all
    assert set(run_all.PLATFORMS) <= set(region.ACTIVITIES)


def test_run_all_selects_by_region(tmp_path, monkeypatch):
    import run_all
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs_fj").mkdir()
    (tmp_path / "configs" / "1234.json").write_text(json.dumps(
        {"phone": PHONE, "province_code": "731", "city_code": "0731"}), encoding="utf-8")
    fj_hn = tmp_path / "configs_fj" / "1234.json"          # 号码在湖南：福建活动跳过
    fj_hn.write_text(json.dumps({"phone": PHONE}), encoding="utf-8")
    fj_new = tmp_path / "configs_fj" / "8000.json"         # 没识别：照跑
    fj_new.write_text(json.dumps({"phone": PHONE2}), encoding="utf-8")
    monkeypatch.setattr(run_all, "BASE", tmp_path)
    keep, skipped = run_all.select_region_confs("bass", [fj_hn, fj_new])
    assert keep == [fj_new]
    assert len(skipped) == 1 and "湖南" in skipped[0] and "福建" in skipped[0]
    keep, skipped = run_all.select_region_confs("qwhd", [tmp_path / "configs" / "1234.json"])
    assert len(keep) == 1 and not skipped


# ---------------------------------------------------------------- 登录响应

def _jwt(payload):
    seg = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{seg}.sig"


def test_from_login_data():
    assert region.from_login_data({"provinceCode": "591", "cityCode": "0596"}) == ("591", "0596")
    assert region.from_login_data({"jwt": _jwt({"prov": "591", "city": "0596"})}) == ("591", "0596")
    assert region.from_login_data({"jwt": _jwt({"data": {"provinceCode": "731"}})}) == ("731", "")
    assert region.from_login_data({"url": "x", "jwt": "not.a-jwt.!"}) == ("", "")
    assert region.from_login_data(None) == ("", "")


def test_config_has_no_default_province(monkeypatch, tmp_path):
    """以前没配地区的号会被默认成湖南 731/0731；现在留空。"""
    import cmcc_sign
    monkeypatch.delenv("CMCC_PROVINCE_CODE", raising=False)
    monkeypatch.delenv("CMCC_CITY_CODE", raising=False)
    path = tmp_path / "1234.json"
    path.write_text(json.dumps({"phone": PHONE, "app_token": "JSESSIONID=x"}), encoding="utf-8")
    cfg = cmcc_sign.Config(str(path))
    assert (cfg.province_code, cfg.city_code) == ("", "")


def test_learn_region_writes_back(monkeypatch, tmp_path):
    import cmcc_sign
    monkeypatch.delenv("CMCC_PROVINCE_CODE", raising=False)
    monkeypatch.delenv("CMCC_CITY_CODE", raising=False)
    path = tmp_path / "1234.json"
    path.write_text(json.dumps({"phone": PHONE, "app_token": "JSESSIONID=x", "other": 1}),
                    encoding="utf-8")
    cfg = cmcc_sign.Config(str(path))
    cmcc_sign.learn_region(cfg, {"url": "u"})                      # 响应没地区：不动
    assert "province_code" not in json.loads(path.read_text(encoding="utf-8"))
    cmcc_sign.learn_region(cfg, {"provinceCode": "591", "cityCode": "0596"})
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert (saved["province_code"], saved["city_code"], saved["other"]) == ("591", "0596", 1)
    assert (cfg.province_code, cfg.city_code) == ("591", "0596")


def test_learn_region_respects_env(monkeypatch, tmp_path):
    import cmcc_sign
    monkeypatch.setenv("CMCC_PROVINCE_CODE", "591")
    monkeypatch.setenv("CMCC_CITY_CODE", "0596")
    path = tmp_path / "1234.json"
    path.write_text(json.dumps({"phone": PHONE}), encoding="utf-8")
    cfg = cmcc_sign.Config(str(path))
    cmcc_sign.learn_region(cfg, {"provinceCode": "731", "cityCode": "0731"})
    assert "province_code" not in json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 抓包导入

def _refresh_entry(tel, prov, city, ts="2026-12-10T10:00:00Z"):
    from cmcc_session import aes_cbc_b64
    body = aes_cbc_b64(json.dumps({"tel": tel, "prov": prov, "city": city}))
    return {"startedDateTime": ts,
            "request": {"url": "https://client.app.coc.10086.cn/biz-orange/DN/refreshSession",
                        "method": "POST", "headers": [{"name": "x-qen", "value": "2"}],
                        "postData": {"text": body}}}


def _login_entry(phone, body_extra, ts="2026-12-10T10:01:00Z"):
    body = {"token": "JSESSIONID=NEW; UID=u; ticketID=x", "userCheckId": format(int(phone), "x"),
            "carrierOperator": "002", "appVersionCode": "12.5.9", **body_extra}
    return {"startedDateTime": ts,
            "request": {"url": "https://wx.10086.cn/qwhdsso/appTokenLogin?sid=X", "method": "POST",
                        "headers": [], "postData": {"text": json.dumps(body)}}}


def _har(*entries):
    return json.dumps({"log": {"entries": list(entries)}})


def test_parse_collects_regions():
    import har_import
    p = har_import.parse_har_text(_har(
        _refresh_entry(PHONE, "591", "0596"),
        _login_entry(PHONE2, {"provinceCode": "591", "cityCode": "0592"})))
    regions = p["regions"]
    assert (regions[PHONE]["province_code"], regions[PHONE]["city_code"]) == ("591", "0596")
    assert regions[PHONE2]["city_code"] == "0592"


@pytest.fixture
def har_base(tmp_path, monkeypatch):
    import har_import
    (tmp_path / "configs").mkdir()
    monkeypatch.setattr(har_import, "BASE", tmp_path)
    monkeypatch.setattr(har_import, "_mark_verified", lambda *a, **k: None)
    return tmp_path


def test_import_without_region_stays_unknown(har_base):
    """抓包里没有地区、原配置也没有：留空，不再默认写成漳州 591/0596。"""
    import har_import
    (har_base / "configs" / "1234.json").write_text(
        json.dumps({"phone": PHONE, "app_token": "old"}), encoding="utf-8")
    with mock.patch.object(har_import, "_verify_national"):
        report = har_import.apply(_har(_login_entry(PHONE, {})))
    saved = json.loads((har_base / "configs" / "1234.json").read_text(encoding="utf-8"))
    assert (saved["province_code"], saved["city_code"]) == ("", "")
    assert any("地区：未识别" in line for line in report)


def test_import_takes_region_from_refresh_session(har_base):
    import har_import
    (har_base / "configs" / "1234.json").write_text(
        json.dumps({"phone": PHONE, "app_token": "old"}), encoding="utf-8")
    with mock.patch.object(har_import, "_verify_national"):
        report = har_import.apply(_har(_refresh_entry(PHONE, "591", "0596"),
                                       _login_entry(PHONE, {})))
    saved = json.loads((har_base / "configs" / "1234.json").read_text(encoding="utf-8"))
    assert (saved["province_code"], saved["city_code"]) == ("591", "0596")
    assert any("地区：福建·漳州" in line for line in report)


def test_region_only_import_fills_existing_config(har_base):
    """只抓到 refreshSession（没有新票据）：只补地区，不算「导入成功」，抓包文件留着。"""
    import har_import
    path = har_base / "configs" / "1234.json"
    path.write_text(json.dumps({"phone": PHONE, "app_token": "keep"}), encoding="utf-8")
    report = har_import.apply(_har(_refresh_entry(PHONE, "591", "0596")))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert (saved["province_code"], saved["city_code"], saved["app_token"]) == ("591", "0596", "keep")
    assert any(line.startswith("· 1234：识别到地区 福建·漳州") for line in report)
    assert not har_import.report_outcome(report)[0]


def test_region_only_import_skips_unknown_and_mismatched(har_base):
    import har_import
    other = har_base / "configs" / "8000.json"
    other.write_text(json.dumps({"phone": "13800138000"}), encoding="utf-8")   # 尾号同、号码不同
    har_import.apply(_har(_refresh_entry(PHONE2, "591", "0596"), _refresh_entry(PHONE, "591", "0596")))
    assert "province_code" not in json.loads(other.read_text(encoding="utf-8"))
    assert not (har_base / "configs" / "1234.json").exists()      # 没有的配置不凭空新建


# ---------------------------------------------------------------- 领券中心

def test_voucher_device_info_uses_account_region():
    pytest.importorskip("Crypto")
    import cmcc_voucher as V
    sent = {}

    def fake_post(session, url, payload, headers):
        sent["data"] = payload["data"]
        return {"retCode": "999999", "retMsg": "stop"}

    for prov, city in (("591", "0592"), ("", "")):
        cfg = SimpleNamespace(province_code=prov, city_code=city)
        with mock.patch.object(V, "_post", side_effect=fake_post), pytest.raises(RuntimeError):
            V.open_session(cfg, "UIDX")
        raw = base64.b64decode(sent["data"])
        plain = V.unpad(V.AES.new(V.PACKING_KEY, V.AES.MODE_CBC, V.PACKING_KEY).decrypt(raw), 16)
        device = json.loads(plain)["deviceInfo"]
        assert (device["loginProvince"], device["loginCity"]) == (prov, city)


# ---------------------------------------------------------------- 地市活动门槛

def test_zhangzhou_skips_other_city_without_login():
    import cmcc_zhangzhou as Z
    cfg = SimpleNamespace(phone=PHONE, province_code="591", city_code="0592")
    with mock.patch.object(Z, "open_session") as op:
        out = Z.run(cfg)
    op.assert_not_called()
    assert out["can_play"] is False and "厦门" in out["skipped"]


def test_zhangzhou_skips_other_province_without_login():
    import cmcc_zhangzhou as Z
    cfg = SimpleNamespace(phone=PHONE, province_code="731", city_code="0731")
    with mock.patch.object(Z, "open_session") as op:
        out = Z.run(cfg)
    op.assert_not_called()
    assert out["token"] == "skip" and "跳过" in out["skipped"]


def test_zhangzhou_unknown_region_still_tries_when_run_by_hand(caplog):
    import cmcc_zhangzhou as Z
    cfg = SimpleNamespace(phone=PHONE, province_code="", city_code="")
    with mock.patch.object(Z, "open_session", return_value=("s", "r")), \
         mock.patch.object(Z, "get_chance", return_value={"code": "CANNOT_PLAY"}), \
         caplog.at_level("INFO", logger="zhangzhou"):
        out = Z.run(cfg)
    assert out["token"] == "ok" and out["draws"] == 0
    assert "未识别" in caplog.text


# ---------------------------------------------------------------- 地市活动进自动运行

def test_auto_gate_city_activity_needs_known_region():
    # 手动跑：没识别照试；自动运行：地市活动不盲试，全国 / 全省活动照旧
    assert region.gate("zhangzhou", {})[0] is True
    ok, why = region.auto_gate("zhangzhou", {})
    assert ok is False and "抓包" in why and "漳州" in why
    assert region.auto_gate("zhangzhou", {"province_code": "591", "city_code": "0596"})[0]
    assert not region.auto_gate("zhangzhou", {"province_code": "591", "city_code": "0592"})[0]
    assert not region.auto_gate("zhangzhou", {"province_code": "591"})[0]   # 只知道省
    assert region.auto_gate("bass", {})[0] and region.auto_gate("qwhd", {})[0]


def test_activity_end_date():
    import datetime as dt
    assert region.ACTIVITIES["zhangzhou"]["ends"] == "2026-12-31"
    assert not region.ended("zhangzhou", dt.date(2026, 12, 31))   # 最后一天照跑
    assert region.ended("zhangzhou", dt.date(2027, 1, 1))
    assert not region.ended("qwhd", dt.date(2099, 1, 1))          # 没登记结束日期


def _run_all_with(tmp_path, monkeypatch, argv, configs):
    import run_all
    d = tmp_path / "configs"
    d.mkdir()
    for name, cfg in configs.items():
        (d / f"{name}.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(run_all, "BASE", tmp_path)
    for key in run_all.PLATFORMS:
        monkeypatch.setitem(run_all.PLATFORMS, key, {**run_all.PLATFORMS[key], "dir": d})
    monkeypatch.setattr(run_all, "load_policy", lambda: {})
    monkeypatch.setattr(sys, "argv", ["run_all.py", *argv, "--dry-run"])
    ran = {}

    def fake_platform(key, confs, *a, **k):
        ran[key] = sorted(Path(c).stem for c in confs)
        return [(key, c, True, 0) for c in ran[key]]
    monkeypatch.setattr(run_all, "run_platform", fake_platform)
    run_all.main()
    return ran


def test_run_all_all_includes_zhangzhou_for_zhangzhou_numbers_only(tmp_path, monkeypatch, capsys):
    ran = _run_all_with(tmp_path, monkeypatch, ["--platform", "all"], {
        "zz": {"phone": PHONE, "app_token": "t", "province_code": "591", "city_code": "0596"},
        "xm": {"phone": PHONE2, "app_token": "t", "province_code": "591", "city_code": "0592"},
        "unk": {"phone": "13800138000", "app_token": "t"},
    })
    assert ran["zhangzhou"] == ["zz"]
    assert ran["qwhd"] == ["unk", "xm", "zz"]           # 全国签到不受影响
    out = capsys.readouterr().out
    assert "厦门" in out and "不盲试" in out


def test_run_all_skips_zhangzhou_after_it_ends(tmp_path, monkeypatch, capsys):
    import run_all
    monkeypatch.setattr(run_all.region, "ended", lambda key, today=None: key == "zhangzhou")
    ran = _run_all_with(tmp_path, monkeypatch, ["--platform", "zhangzhou"], {
        "zz": {"phone": PHONE, "app_token": "t", "province_code": "591", "city_code": "0596"},
    })
    assert "zhangzhou" not in ran
    assert "活动已结束" in capsys.readouterr().out


def test_zhangzhou_credential_handling():
    import run_all
    script = Path("cmcc_zhangzhou.py")
    # 用的是全国签到同一张 app_token：失效判定、恢复判定与 qwhd 一致
    assert ":qwhd:app_token:" in run_all._credential_key(script, Path("configs/a.json"))
    assert run_all._credential_recovered(script, "[INFO] 活动会话建立成功（app_token）")
    assert not run_all._credential_recovered(script, "执行失败：网络错误")


# ---------------------------------------------------------------- 控制台

def test_scan_accounts_shows_region(tmp_path, monkeypatch):
    import dashboard
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs_fj").mkdir()
    (tmp_path / "configs" / "1234.json").write_text(json.dumps(
        {"phone": PHONE, "app_token": "t", "province_code": "591", "city_code": "0596"}),
        encoding="utf-8")
    (tmp_path / "configs" / "8000.json").write_text(json.dumps(
        {"phone": PHONE2, "app_token": "t"}), encoding="utf-8")
    (tmp_path / "configs_fj" / "1234.json").write_text(json.dumps(
        {"phone": PHONE, "bearer_token": "b"}), encoding="utf-8")
    monkeypatch.setattr(dashboard, "_data_root", lambda: tmp_path)
    rows = {(a["plat"], a["key"]): a for a in dashboard.scan_accounts()}
    assert rows[("qwhdhub", "1234")]["region"] == "福建·漳州"
    assert rows[("BASS", "1234")]["region"] == "福建·漳州"       # 同号的福建活动配置借用
    assert rows[("qwhdhub", "8000")]["region"] == ""
    assert rows[("qwhdhub", "8000")]["province_code"] == ""
    assert "山海漳州翻卡" in rows[("qwhdhub", "1234")]["regional_activities"]
    assert rows[("qwhdhub", "8000")]["regional_activities"] == []


def test_account_table_has_region_column():
    js = (Path(__file__).resolve().parent.parent / "static" / "js" / "activities.js").read_text(
        encoding="utf-8")
    assert "col-region" in js and "a.region" in js
