"""领券中心（cmcc_voucher.py）与 HAR 导入的回归测试。

封包密钥、签名公式、URL 末段这三项都来自抓包实测值，写死在测试里防止回归。
不发真实网络请求。
"""

import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock


def active_coupon(**extra):
    """一张当前有效的券；日期动态生成，避免写死后随时间过期。"""
    now = datetime.now()
    row = {
        "batchID": "b1", "cardName": "话费券", "cardInfo": "无门槛",
        "obtainEffTime": (now - timedelta(days=1)).strftime("%Y%m%d%H%M%S"),
        "obtainExpTime": (now + timedelta(days=1)).strftime("%Y%m%d%H%M%S"),
        "userObtainNum": "0",
    }
    row.update(extra)
    return row

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离真实全局配置

import cmcc_voucher as V        # noqa: E402
import har_import as HI         # noqa: E402


# UID / SIGN 来自抓包实测；手机号用测试允许的合成号，URL 末段按同一密钥重算
UID = "mhrzaf3b0bdb4949b443c8559bb0a97d"
PHONE = "13800138000"
SIGN = "078091882a02b3486590c008ceb7e40b"
SEGMENT = "c244Qmdac3M1c1Q3LzEyRFBtZ1dYUT09"


class TestCrypto(unittest.TestCase):
    def test_packet_roundtrip(self):
        payload = {"loginNo": PHONE, "busiType": "jx"}
        self.assertEqual(json.loads(V.decode_packet(V.encode_packet(payload))), payload)

    def test_sign_matches_capture(self):
        self.assertEqual(V.build_sign(UID), SIGN)

    def test_path_segment_is_encrypted_phone(self):
        self.assertEqual(V.encode_packet(PHONE), SEGMENT)

    def test_uid_from_token(self):
        token = f"JSESSIONID=abc; UID={UID}; Comment=SessionServer-unity; ticketID=NingBo"
        self.assertEqual(V.uid_from_token(token), UID)
        self.assertEqual(V.uid_from_token("JSESSIONID=abc"), "")

    def test_msg_id_shape(self):
        decoded = V.decode_packet(V._msg_id())
        self.assertEqual(len(decoded), 25)
        self.assertTrue(decoded[:13].isdigit())


class TestAmount(unittest.TestCase):
    def test_coupon_value_with_unit(self):
        self.assertEqual(V.coupon_amount({"couponValue": "0.2", "unitName": "元"}), "0.2元")
        self.assertEqual(V.coupon_amount({"couponValue": "0.1", "unitName": "元"}), "0.1元")

    def test_missing_value_or_unit(self):
        self.assertEqual(V.coupon_amount({"couponValue": "", "unitName": "元"}), "")
        self.assertEqual(V.coupon_amount({}), "")


class TestClaimable(unittest.TestCase):
    NOW = datetime(2026, 11, 28, 17, 0, 0)

    def row(self, **kw):
        base = {"batchID": "b1", "cardName": "券", "obtainEffTime": "",
                "obtainExpTime": "", "userObtainNum": "0"}
        base.update(kw)
        return base

    def test_open_and_unclaimed(self):
        rows = [self.row(obtainEffTime="20261128100000",
                         obtainExpTime="20261130235959")]
        self.assertEqual(V.claimable(rows, self.NOW), rows)

    def test_not_yet_open(self):
        rows = [self.row(obtainEffTime="20261128200000")]
        self.assertEqual(V.claimable(rows, self.NOW), [])

    def test_expired(self):
        rows = [self.row(obtainExpTime="20261127100000")]
        self.assertEqual(V.claimable(rows, self.NOW), [])

    def test_already_claimed(self):
        rows = [self.row(userObtainNum="2")]
        self.assertEqual(V.claimable(rows, self.NOW), [])

    def test_paid_flow_business_coupon_skipped_by_default(self):
        """5GB/10GB 流量业务券要花钱订购，默认不领（用户 2026-12-06）。"""
        for name in ("10GB通用流量业务券", "7天5GB通用流量业务券"):
            rows = [self.row(cardName=name)]
            self.assertEqual(V.claimable(rows, self.NOW), [], name)

    def test_paid_flow_business_coupon_can_be_requested(self):
        rows = [self.row(cardName="10GB通用流量业务券")]
        self.assertEqual(V.claimable(rows, self.NOW, include_paid=True), rows)

    def test_threshold_coupons_skipped_by_default(self):
        """首充 / 助力类券有门槛，默认不领。"""
        for name, info in (
            ("超值10元卡", "限时福利，首充50元送50元"),
            ("【助力解锁】2GB流量月包券", "卡券兑换-2GB流量月包"),
        ):
            rows = [self.row(cardName=name, cardInfo=info)]
            self.assertEqual(V.claimable(rows, self.NOW), [], name)
            self.assertEqual(V.claimable(rows, self.NOW, include_threshold=True), rows, name)

    def test_no_threshold_coupon_kept(self):
        """「无门槛」不能被「门槛」误杀。"""
        rows = [self.row(cardName="话费兑换券", cardInfo="无门槛话费兑换券")]
        self.assertEqual(V.claimable(rows, self.NOW), rows)


class TestFlow(unittest.TestCase):
    def cfg(self):
        cfg = mock.Mock()
        cfg.app_token = f"JSESSIONID=abc; UID=expired; ticketID=NingBo"
        cfg.voucher_uid = UID
        cfg.phone = PHONE
        cfg.province_code = "591"
        cfg.city_code = "0596"
        return cfg

    def test_dry_run_does_not_receive(self):
        rows = [active_coupon()]
        with mock.patch.object(V, "open_session"), \
             mock.patch.object(V, "coupon_query", return_value=rows), \
             mock.patch.object(V, "receive") as receive:
            lines = V.run(self.cfg(), False)
        receive.assert_not_called()
        self.assertTrue(any("dry-run" in line for line in lines))

    def test_go_claims_and_records(self):
        rows = [active_coupon(couponValue="0.2", unitName="元")]
        with mock.patch.object(V, "open_session"), \
             mock.patch.object(V, "coupon_query", return_value=rows), \
             mock.patch.object(V, "receive", return_value={"retCode": "000000", "retMsg": "成功"}), \
             mock.patch.object(V, "record_award") as record:
            lines = V.run(self.cfg(), True)
        record.assert_called_once()
        self.assertTrue(any("[已领]" in line for line in lines))
        self.assertTrue(any("0.2元" in line for line in lines))

    def test_go_skips_paid_coupon_and_does_not_record(self):
        """付费券既不领，也不进战报。"""
        rows = [active_coupon(cardName="10GB通用流量业务券", cardInfo="含流量和视频会员周卡")]
        with mock.patch.object(V, "open_session"), \
             mock.patch.object(V, "coupon_query", return_value=rows), \
             mock.patch.object(V, "receive") as receive, \
             mock.patch.object(V, "record_award") as record:
            lines = V.run(self.cfg(), True)
        receive.assert_not_called()
        record.assert_not_called()
        self.assertTrue(any("付费跳过" in line for line in lines))

    def test_go_skips_threshold_coupon(self):
        rows = [active_coupon(cardName="超值10元卡", cardInfo="限时福利，首充50元送50元")]
        with mock.patch.object(V, "open_session"), \
             mock.patch.object(V, "coupon_query", return_value=rows), \
             mock.patch.object(V, "receive") as receive:
            lines = V.run(self.cfg(), True)
        receive.assert_not_called()
        self.assertTrue(any("有门槛跳过" in line for line in lines))

    def test_coupon_query_parses_encrypted_payload(self):
        detail = {"batchID": "2003300567425880064", "cardName": "1GB流量日包券",
                  "cardInfo": "卡券兑换活动", "obtainEffTime": "20261128000000",
                  "obtainExpTime": "20261130235959", "userObtainNum": "0"}
        payload = {"busiData": [{"batchInfo": [detail]}]}
        resp = {"retCode": "000000",
                "data": {"outParam": V.encode_packet(json.dumps(payload, ensure_ascii=False))}}
        with mock.patch.object(V, "_post", return_value=resp):
            rows = V.coupon_query(mock.Mock(), self.cfg())
        self.assertEqual(rows[0]["batchID"], detail["batchID"])


class TestHarImport(unittest.TestCase):
    def test_extract_voucher_uid_and_phone(self):
        init_data = json.dumps({"UID": UID, "sign": SIGN, "deviceInfo": {}},
                               separators=(",", ":"))
        # initMessage 用单层封包
        data = V._aes_encode(init_data.encode(), double=False)
        inparam = V.encode_packet({"loginNo": PHONE, "busiType": "jx"})
        har = {"log": {"entries": [
            {"startedDateTime": "2026-11-28T09:23:18Z", "request": {
                "url": "https://touch.10086.cn/i/v1/cust/initMessage",
                "postData": {"text": json.dumps({"data": data, "channel": "12"})}}},
            {"startedDateTime": "2026-11-28T09:23:35Z", "request": {
                "url": f"https://touch.10086.cn/i/v1/cust/couponQry/{SEGMENT}",
                "postData": {"text": json.dumps({"inParam": inparam, "msgId": V._msg_id()})}}},
        ]}}
        parsed = HI.parse_har_text(json.dumps(har))
        self.assertEqual(parsed["voucher"], {
            PHONE: {"uid": UID, "ts": "2026-11-28T09:23:35Z"}})


if __name__ == "__main__":
    unittest.main()
