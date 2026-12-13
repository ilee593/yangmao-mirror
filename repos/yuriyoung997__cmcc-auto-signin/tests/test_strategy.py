# -*- coding: utf-8 -*-
"""策略包：验签、严格校验、联网更新与断网回退、登记表覆盖、发布工具。

纯离线：联网全部用假的 get 代替；密钥在测试里现生成，不碰真实私钥。
"""
import base64
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import region  # noqa: E402
import strategy  # noqa: E402

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ed25519  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
URL = "https://wx.10086.cn/qwhdhub/flipcard/1026999999?A_C_CODE=abc&channelId=P1"


def _keypair():
    priv = ed25519.Ed25519PrivateKey.generate()
    raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return priv, strategy.key_id_of(raw), base64.b64encode(raw).decode()


@pytest.fixture
def key(monkeypatch, tmp_path):
    priv, kid, pub = _keypair()
    monkeypatch.setattr(strategy, "PUBLIC_KEYS", {kid: pub})
    monkeypatch.setenv("CMCC_STRATEGY_DIR", str(tmp_path / "strategy"))
    strategy.reset_cache()
    yield priv, kid
    strategy.reset_cache()


def payload(version=1, **acts):
    return {"schema": 1, "version": version, "issued_at": "2026-12-11", "note": "测试",
            "activities": acts or {"voucher": {"enabled": True}}}


def signed(key, obj):
    priv, kid = key
    return strategy.sign(obj, priv, kid)


# ---------------------------------------------------------------- 验签

def test_sign_and_verify_roundtrip(key):
    pack = strategy.verify(signed(key, payload(3, zhangzhou={"ends": "2027-01-31", "params": {"url": URL}})))
    assert pack.version == 3 and pack.key_id == key[1]
    assert pack.activities["zhangzhou"] == {"ends": "2027-01-31", "params": {"url": URL}}


def test_tampered_payload_rejected(key):
    env = json.loads(signed(key, payload(1, voucher={"enabled": True})))
    body = json.loads(base64.b64decode(env["payload"]))
    body["activities"]["voucher"]["enabled"] = False
    env["payload"] = base64.b64encode(json.dumps(body).encode()).decode()
    with pytest.raises(strategy.PackError, match="签名校验失败"):
        strategy.verify(json.dumps(env).encode())


def test_other_key_rejected(key):
    other = _keypair()
    raw = strategy.sign(payload(), other[0], other[1])
    with pytest.raises(strategy.PackError, match="受信任"):
        strategy.verify(raw)
    # 冒用受信任的 key_id 也不行
    env = json.loads(raw)
    env["key_id"] = key[1]
    with pytest.raises(strategy.PackError, match="签名校验失败"):
        strategy.verify(json.dumps(env).encode())


def test_no_public_key_means_feature_off(monkeypatch, tmp_path):
    monkeypatch.setattr(strategy, "PUBLIC_KEYS", {})
    monkeypatch.setenv("CMCC_STRATEGY_DIR", str(tmp_path))
    strategy.reset_cache()
    with pytest.raises(strategy.PackError, match="没有配置"):
        strategy.verify(b"{}")
    assert strategy.current() is None
    assert strategy.auto_refresh() is None


def test_envelope_and_size_limits(key):
    with pytest.raises(strategy.PackError, match="太大"):
        strategy.verify(b" " * (strategy.MAX_BYTES + 1))
    with pytest.raises(strategy.PackError, match="JSON"):
        strategy.verify(b"not json")
    env = json.loads(signed(key, payload()))
    env["extra"] = 1
    with pytest.raises(strategy.PackError, match="外层"):
        strategy.verify(json.dumps(env).encode())


# ---------------------------------------------------------------- 内容校验

@pytest.mark.parametrize("acts, msg", [
    ({"zhangzhou": {"params": {"url": "https://evil.example/qwhdhub/flipcard/1"}}}, "主机"),
    ({"zhangzhou": {"params": {"url": "http://wx.10086.cn/qwhdhub/flipcard/1"}}}, "https"),
    ({"zhangzhou": {"params": {"url": "https://a@wx.10086.cn/qwhdhub/flipcard/1"}}}, "账号或端口"),
    ({"zhangzhou": {"params": {"url": "https://wx.10086.cn:8443/qwhdhub/flipcard/1"}}}, "账号或端口"),
    ({"zhangzhou": {"params": {"url": "https://wx.10086.cn/other/1"}}}, "路径"),
    ({"zhangzhou": {"params": {"url": "https://wx.10086.cn/qwhdhub/flipcard/../x"}}}, "路径"),
    ({"zhangzhou": {"params": {"url": "https://wx.10086.cn/qwhdhub/flipcard/1 x"}}}, "空白"),
    ({"zhangzhou": {"params": {"cmd": "rm"}}}, "不支持参数"),
    ({"voucher": {"params": {"url": URL}}}, "不支持参数"),
    ({"voucher": {"script": "x.py"}}, "不认识的字段"),
    ({"voucher": {"enabled": "yes"}}, "true / false"),
    ({"voucher": {"name": "a\nb"}}, "单行"),
    ({"voucher": {"provinces": ["59"]}}, "编码"),
    ({"zhangzhou": {"cities": ["596"]}}, "编码"),
    ({"zhangzhou": {"ends": "2026-13-01"}}, "有效日期"),
    ({"zhangzhou": {"ends": "20261231"}}, "YYYY-MM-DD"),
    ({"zhangzhou": {"starts": "2027-01-02", "ends": "2027-01-01"}}, "晚于"),
])
def test_bad_content_rejected(acts, msg):
    with pytest.raises(strategy.PackError, match=msg):
        strategy.validate_payload(payload(1, **acts))


def test_top_level_rules():
    with pytest.raises(strategy.PackError, match="不认识的字段"):
        strategy.validate_payload({**payload(), "exec": "x"})
    with pytest.raises(strategy.PackError, match="比本程序新"):
        strategy.validate_payload({**payload(), "schema": strategy.SCHEMA + 1})
    for v in (0, -1, "2", 1.5, True):
        with pytest.raises(strategy.PackError, match="version"):
            strategy.validate_payload({**payload(), "version": v})


def test_duplicate_keys_rejected(key):
    priv, kid = key
    body = b'{"schema":1,"version":1,"activities":{},"version":9}'
    env = {"format": strategy.FORMAT, "key_id": kid,
           "payload": base64.b64encode(body).decode(),
           "signature": base64.b64encode(priv.sign(strategy.SIGN_CONTEXT + body)).decode()}
    with pytest.raises(strategy.PackError, match="重复"):
        strategy.verify(json.dumps(env).encode())


def test_unknown_activity_ignored_for_newer_programs():
    pack = strategy.validate_payload(payload(1, future_act={"anything": 1}, voucher={"enabled": False}))
    assert pack.ignored == ("future_act",)
    assert set(pack.activities) == {"voucher"}


def test_repo_source_pack_is_valid():
    obj = json.loads((ROOT / "strategy" / "pack.src.json").read_text(encoding="utf-8"))
    pack = strategy.validate_payload(obj)
    assert not pack.ignored                      # 源文件只写本版认识的活动
    assert set(pack.activities) <= set(region.ACTIVITIES)


def test_repo_public_keys_well_formed():
    for kid, pub in strategy.PUBLIC_KEYS.items():
        raw = base64.b64decode(pub, validate=True)
        assert len(raw) == 32 and strategy.key_id_of(raw) == kid


# ---------------------------------------------------------------- 联网更新与回退

def fake_get(mapping):
    def get(url):
        val = mapping[url]
        if isinstance(val, Exception):
            raise val
        return val
    return get


def test_refresh_installs_newer_and_keeps_it_offline(key):
    v2 = signed(key, payload(2, voucher={"enabled": False}))
    res = strategy.refresh(urls=["https://a/p"], get=fake_get({"https://a/p": v2}), now=1000)
    assert res["changed"] and res["version"] == 2
    assert strategy.current().version == 2
    # 断网：继续用本地 v2
    res = strategy.refresh(urls=["https://a/p"], get=fake_get({"https://a/p": OSError("timeout")}), now=2000)
    assert not res["ok"] and "本地 v2" in res["msg"]
    assert strategy.current().version == 2
    assert strategy.status()["version"] == 2


def test_refresh_rejects_rollback_and_bad_signature(key):
    v3 = signed(key, payload(3))
    strategy.refresh(urls=["https://a/p"], get=fake_get({"https://a/p": v3}))
    v1 = signed(key, payload(1, voucher={"enabled": False}))
    res = strategy.refresh(urls=["https://a/p"], get=fake_get({"https://a/p": v1}))
    assert not res["ok"] and "旧" in res["msg"]
    assert strategy.current().version == 3
    forged = strategy.sign(payload(9), _keypair()[0], key[1])
    res = strategy.refresh(urls=["https://a/p"], get=fake_get({"https://a/p": forged}))
    assert not res["ok"] and strategy.current().version == 3


def test_refresh_falls_through_to_mirror(key):
    good = signed(key, payload(2))
    res = strategy.refresh(urls=["https://a/p", "https://b/p"],
                           get=fake_get({"https://a/p": b"<html>blocked</html>", "https://b/p": good}))
    assert res["changed"] and strategy.current().version == 2


def test_same_version_is_up_to_date(key):
    raw = signed(key, payload(2))
    strategy.refresh(urls=["u"], get=fake_get({"u": raw}))
    res = strategy.refresh(urls=["u"], get=fake_get({"u": raw}))
    assert res == {"ok": True, "changed": False, "version": 2, "msg": "策略包已是最新 v2"}


def test_corrupt_local_pack_falls_back_to_builtin(key, tmp_path):
    strategy.refresh(urls=["u"], get=fake_get({"u": signed(key, payload(2, voucher={"enabled": False}))}))
    assert region.disabled("voucher")
    path = Path(strategy._dir()) / strategy.PACK_FILE
    path.write_text(path.read_text(encoding="utf-8").replace('"signature": "', '"signature": "AA'),
                    encoding="utf-8")
    assert strategy.current() is None
    assert not region.disabled("voucher")         # 回到内置登记表


def test_auto_refresh_respects_interval_and_offline(key, monkeypatch):
    calls = []

    def get(url):
        calls.append(url)
        raise OSError("down")

    monkeypatch.delenv("CMCC_STRATEGY_OFFLINE", raising=False)
    assert strategy.auto_refresh(now=10_000, urls=["u"], get=get)["ok"] is False
    assert strategy.auto_refresh(now=10_000 + 60, urls=["u"], get=get) is None      # 失败后 1 小时内不再试
    assert strategy.auto_refresh(now=10_000 + 3601, urls=["u"], get=get) is not None
    assert len(calls) == 2
    monkeypatch.setenv("CMCC_STRATEGY_OFFLINE", "1")
    assert strategy.auto_refresh(now=10_000 + 99_999, urls=["u"], get=get) is None


# ---------------------------------------------------------------- 登记表覆盖

def install(key, obj):
    res = strategy.refresh(urls=["u"], get=fake_get({"u": signed(key, obj)}))
    assert res["changed"], res


def test_pack_overrides_registry(key):
    zz = {"province_code": "591", "city_code": "0596"}
    xm = {"province_code": "591", "city_code": "0592"}
    assert region.gate("zhangzhou", xm)[0] is False
    install(key, payload(2, zhangzhou={"cities": ["0592", "0596"], "ends": "2027-01-31", "name": "漳厦翻卡"},
                         voucher={"enabled": False}))
    assert region.gate("zhangzhou", xm)[0] is True and region.gate("zhangzhou", zz)[0] is True
    assert region.ended("zhangzhou", dt.date(2027, 1, 5)) is False          # 延期生效
    assert region.ended("zhangzhou", dt.date(2027, 2, 1)) is True
    assert region.ACTIVITIES["zhangzhou"]["ends"] == "2026-12-31"            # 内置表本身不被改
    ok, why = region.gate("voucher", zz)
    assert not ok and "停用" in why
    assert region.offline("voucher", dt.date(2026, 12, 11)) == "活动已停用（策略包）"
    assert "漳厦翻卡" in [region.activity(a)["name"] for a in region.regional_for("591", "0592")]


def test_offline_by_dates(key):
    install(key, payload(2, wed={"starts": "2026-12-20", "ends": "2026-12-25"}))
    assert "才开始" in region.offline("wed", dt.date(2026, 12, 19))
    assert region.offline("wed", dt.date(2026, 12, 20)) == ""
    assert region.offline("wed", dt.date(2026, 12, 25)) == ""
    assert "结束" in region.offline("wed", dt.date(2026, 12, 26))


def test_run_all_skips_offline_activity(key, capsys):
    import run_all
    install(key, payload(2, voucher={"enabled": False}))
    assert run_all.run_voucher(dry_run=True) == []
    assert "[领券中心] 活动已停用（策略包），跳过" in capsys.readouterr().out


def test_pack_cannot_enable_wip(key, monkeypatch):
    import features
    monkeypatch.delenv("CMCC_ENABLE_WIP", raising=False)
    install(key, payload(2, qqt={"enabled": True}))
    assert features.blocked("qqt") is True


def test_zhangzhou_url_from_pack(key):
    import cmcc_zhangzhou as Z
    assert Z.flipcard_url() == Z.FLIPCARD_URL and Z.activity_id() == "1026091528"
    install(key, payload(2, zhangzhou={"params": {"url": URL}}))
    assert Z.flipcard_url() == URL and Z.activity_id() == "1026999999"


# ---------------------------------------------------------------- 发布工具

def test_tool_installs_public_key(tmp_path):
    sys.path.insert(0, str(ROOT / "tools"))
    import strategy_pack as T
    mod = tmp_path / "strategy.py"
    mod.write_text('X = 1\nPUBLIC_KEYS: dict[str, str] = {}\n\nY = 2\n', encoding="utf-8")
    T.install_public_key("abc123", "QUFB", module=mod)
    T.install_public_key("def456", "QkJC", module=mod)
    ns = {}
    exec(mod.read_text(encoding="utf-8"), ns)
    assert ns["PUBLIC_KEYS"] == {"abc123": "QUFB", "def456": "QkJC"} and ns["Y"] == 2


def test_tool_default_source_matches_registry():
    sys.path.insert(0, str(ROOT / "tools"))
    import strategy_pack as T
    src = T.default_source()
    pack = strategy.validate_payload(src)
    assert set(pack.activities) == set(region.ACTIVITIES)
    assert pack.activities["zhangzhou"]["ends"] == region.ACTIVITIES["zhangzhou"]["ends"]
