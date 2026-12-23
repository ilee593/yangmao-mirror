# -*- coding: utf-8 -*-
"""v3.3 控制台后端汇总口径（/api/state.v3）离线测试。"""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import dashboard  # noqa: E402

PHONE1 = "13800001234"
PHONE2 = "13900005678"
PHONE3 = "13800008000"
TODAY = date.today().isoformat()
YESTERDAY = (date.today() - timedelta(days=1)).isoformat()
LAST_MONTH = (date.today().replace(day=1) - timedelta(days=1)).isoformat()


def _raw(key, plat, phone, **kw):
    base = {"key": key, "plat": plat, "file": f"configs/{key}.json", "phone": phone,
            "token_state": "filled", "region": "福建·漳州", "account_type": "normal",
            "has_bark": False, "has_sendkey": False, "has_pushplus": False,
            "device_group": "", "device_model": "", "xk_shared_with": [],
            "stats": {"last_run": "12-23 20:54"}}
    base.update(kw)
    return base


def test_v3_metrics_buckets_and_ledger_filters():
    recs = [
        # 今天：月包 / 券包 / 日包 / 直充 / 券类
        {"at": f"{TODAY} 10:00", "account": PHONE1, "source": "累计签到",
         "name": "15签5GB流量月包券", "kind": "flow", "size_mb": 5120, "yuan": 0},
        {"at": f"{TODAY} 10:01", "account": PHONE1, "source": "环闽寻宝",
         "name": "7GB流量券包", "kind": "flow", "size_mb": 7168, "yuan": 0},
        {"at": f"{TODAY} 10:02", "account": PHONE1, "source": "游戏币",
         "name": "100MB流量日包券", "kind": "flow", "size_mb": 100, "yuan": 0},
        {"at": f"{TODAY} 10:03", "account": PHONE1, "source": "天天大转盘",
         "name": "1GB流量日包", "kind": "flow", "size_mb": 1024, "yuan": 0},
        # 话费：大额 >=1 与碎券
        {"at": f"{TODAY} 10:04", "account": PHONE1, "source": "养成领奖",
         "name": "7元话费券", "kind": "fee", "size_mb": 0, "yuan": 7.0},
        {"at": f"{TODAY} 10:05", "account": PHONE1, "source": "游戏币",
         "name": "0.1元话费兑换券", "kind": "fee", "size_mb": 0, "yuan": 0.1},
        {"at": f"{TODAY} 10:06", "account": PHONE1, "source": "游戏币",
         "name": "0.05元话费券", "kind": "fee", "size_mb": 0, "yuan": 0.05},
        # 昨天流量（给 hist 倒数第二格）
        {"at": f"{YESTERDAY} 09:00", "account": PHONE1, "source": "游戏币",
         "name": "500M流量月包", "kind": "flow", "size_mb": 500, "yuan": 0},
        # 上月记录：进 ledger 但不进本月/今日
        {"at": f"{LAST_MONTH} 09:00", "account": PHONE1, "source": "累计签到",
         "name": "5GB流量月包券", "kind": "flow", "size_mb": 5120, "yuan": 0},
        # 应剔除的三类：ignored / need_recharge / 非 flow|fee
        {"at": f"{TODAY} 10:07", "account": PHONE1, "source": "x",
         "name": "14签1GB日包(需激活)", "kind": "flow", "size_mb": 1024,
         "yuan": 0, "ignored": True},
        {"at": f"{TODAY} 10:08", "account": PHONE1, "source": "x",
         "name": "10GB通用流量业务券", "kind": "coupon", "size_mb": 10240,
         "yuan": 0, "need_recharge": True},
        {"at": f"{TODAY} 10:09", "account": PHONE1, "source": "x",
         "name": "打车券", "kind": "other", "size_mb": 0, "yuan": 5},
    ]
    raw_nat = _raw("3239", "qwhdhub", PHONE1, device_group="grpA", account_type="global",
                   device_model="iPhone18,2", xk_shared_with=["4167"], has_bark=True)
    raw_bass = _raw("3239", "BASS", PHONE1, file="configs_fj/3239.json")
    raw_nat2 = _raw("4167", "qwhdhub", PHONE2, device_group="grpA",
                    device_model="iPhone18,2", xk_shared_with=["3239"])
    raw_bass3 = _raw("9001", "BASS", PHONE3, file="configs_fj/9001.json")
    phones = {
        PHONE1: {"phone": PHONE1, "plats": {"qwhdhub": raw_nat, "BASS": raw_bass}},
        PHONE2: {"phone": PHONE2, "plats": {"qwhdhub": raw_nat2}},
        PHONE3: {"phone": PHONE3, "plats": {"BASS": raw_bass3}},
    }
    v = dashboard._v3_view([raw_nat, raw_bass, raw_nat2, raw_bass3], phones, records=recs)

    m = v["kpi"]["month"]
    assert m["flow_mb"] == 13912.0 and m["month_pkg_mb"] == 5620.0
    assert m["pack_mb"] == 7168.0 and m["day_mb"] == 1124.0
    assert m["fee_count"] == 3 and m["fee_yuan"] == 7.15
    assert m["fee_big_count"] == 1 and m["fee_big_yuan"] == 7.0
    assert m["fee_small_count"] == 2 and m["fee_small_yuan"] == 0.15
    t = v["kpi"]["today"]
    assert t["flow_mb"] == 13412.0 and t["fee_count"] == 3

    # 记录只保留有效 flow/fee：includes 上月 1 条 + 今天/昨天 8 条 = 9
    assert len(v["ledger"]["records"]) == 9
    buckets = {r["name"]: r["bucket"] for r in v["ledger"]["records"]}
    assert buckets["7GB流量券包"] == "pack"
    assert buckets["15签5GB流量月包券"] == "month"
    assert buckets["100MB流量日包券"] == "day"
    assert buckets["1GB流量日包"] == "day"
    by_name = {r["name"]: r for r in v["ledger"]["records"]}
    assert by_name["100MB流量日包券"]["voucher"] is True
    assert by_name["1GB流量日包"]["voucher"] is False
    assert "url" not in by_name["1GB流量日包"]
    assert all(r["name"] not in ("14签1GB日包(需激活)", "10GB通用流量业务券", "打车券")
               for r in v["ledger"]["records"])

    # 账号视图
    accs = {a["phone"]: a for a in v["accounts"]}
    a1 = accs[PHONE1]
    assert a1["id"] == "1234" and a1["type"] == "global"
    assert a1["device_group"] == "grpA" and a1["device_model"] == "iPhone18,2"
    assert a1["shared_with"] == [PHONE2]
    assert a1["has_nat"] and a1["has_bass"] and a1["has_bark"]
    assert a1["nat_file"] == "configs/3239.json" and a1["bass_file"] == "configs_fj/3239.json"
    assert a1["earn"] == {"month_mb": 13912.0, "month_pkg_mb": 5620.0,
                          "pack_mb": 7168.0, "day_mb": 1124.0, "today_mb": 13412.0,
                          "month_yuan": 7.15, "month_fee_n": 3,
                          "today_yuan": 7.15, "today_fee_n": 3}
    assert len(a1["hist"]) == 7 and a1["hist"][-1] == 13412.0
    assert a1["hist"][-2] == 500.0
    a3 = accs[PHONE3]
    assert not a3["has_nat"] and a3["has_bass"]
    assert a3["nat_file"] == "" and a3["bass_file"] == "configs_fj/9001.json"

    # 来源占比（只统计本月 flow）
    mix = v["source_mix"]["all"]
    d = {x["name"]: x["mb"] for x in mix}
    assert d["累计签到"] == 5120.0 and d["环闽寻宝"] == 7168.0
    assert d["游戏币"] == 600.0 and d["天天大转盘"] == 1024.0
    assert v["source_mix"]["by_phone"][PHONE1][0]["mb"] == 7168.0

    # 隐藏字段：不暴露 xk/imei/cid 原值或 token 字段
    import json as _json
    blob = _json.dumps(v, ensure_ascii=False)
    for bad in ("app_token", "bearer_token", "xk_shared_with", "imei", "cid"):
        assert bad not in blob


def test_v3_empty_records_safe():
    raw = _raw("3239", "qwhdhub", PHONE1)
    phones = {PHONE1: {"phone": PHONE1, "plats": {"qwhdhub": raw}}}
    v = dashboard._v3_view([raw], phones, records=[])
    assert v["kpi"]["month"]["flow_mb"] == 0.0
    assert v["source_mix"] == {"all": [], "by_phone": {}}
    assert v["accounts"][0]["hist"] == [0.0] * 7
    assert v["ledger"]["records"] == []


def test_sms_kicked_peers_uses_device_group():
    accts = [
        {"phone": PHONE1, "device_group": "A"},
        {"phone": PHONE2, "device_group": "A"},
        {"phone": PHONE3, "device_group": "B"},
        {"phone": "13800138000", "device_group": ""},
    ]
    assert dashboard._sms_kicked_peers(accts, PHONE1) == [PHONE2]
    assert dashboard._sms_kicked_peers(accts, PHONE3) == []
    assert dashboard._sms_kicked_peers(accts, "13800138000") == []

def test_v3_normalizes_legacy_short_account_phone():
    """旧流水只存 4 位尾号：同尾号有唯一完整号时归并过去（台账/来源占比不重复不丢）。"""
    recs = [
        {"at": f"{TODAY} 10:00", "account": PHONE1, "source": "累计签到",
         "name": "5GB流量月包券", "kind": "flow", "size_mb": 5120, "yuan": 0},
        {"at": f"{TODAY} 10:01", "account": "1234", "source": "游戏币",
         "name": "100MB流量日包", "kind": "flow", "size_mb": 100, "yuan": 0},
    ]
    raw_nat = _raw("3239", "qwhdhub", PHONE1)
    phones = {PHONE1: {"phone": PHONE1, "plats": {"qwhdhub": raw_nat}}}
    v = dashboard._v3_view([raw_nat], phones, records=recs)
    assert [r["phone"] for r in v["ledger"]["records"]] == [PHONE1, PHONE1]
    assert all(r["tail"] == "1234" for r in v["ledger"]["records"])
    mix = {x["name"]: x["mb"] for x in v["source_mix"]["all"]}
    assert mix == {"累计签到": 5120.0, "游戏币": 100.0}
    assert set(v["source_mix"]["by_phone"]) == {PHONE1}
    assert v["source_mix"]["by_phone"][PHONE1][0]["name"] == "累计签到"
    assert v["kpi"]["month"]["flow_mb"] == 5220.0

