# -*- coding: utf-8 -*-
"""接口响应分类：非对象 JSON 不重试、网络异常按原因区分、非网络异常不重试。

背景：`_norm` 对「合法 JSON 但不是对象」的响应直接 `j.get`，抛 AttributeError
被 api_get/api_post 的 `except Exception` 当成网络异常重发一遍，既浪费时间也
让日志显示成「网络异常」。这里把三类结果分开，并用假会话验证重试次数。
"""
import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离持久化文件（见 tests/_guard.py）
import common  # noqa: E402


class _Resp:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class _FakeSession:
    """按需返回响应或抛异常，并记录被调用次数（不发出任何真实请求）。"""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def _call(self, **kw):
        self.calls.append(kw)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result

    def get(self, url, **kw):
        return self._call(**kw)

    def post(self, url, **kw):
        return self._call(**kw)


def _call(method, session, **kw):
    if method == "get":
        return common.api_get(session, "https://example.invalid/x", **kw)
    return common.api_post(session, "https://example.invalid/x", **kw)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """重试退避不打真实 sleep，测试只关心次数。"""
    monkeypatch.setattr(common.time, "sleep", lambda *_: None)


@pytest.mark.parametrize("method", ["get", "post"])
def test_non_object_json_returns_code_minus_two_without_retry(method):
    session = _FakeSession(_Resp(["a", "b"]))
    res = _call(method, session, retries=2)
    assert res["ok"] is False
    assert res["code"] == -2
    assert "格式异常" in res["msg"]
    assert res["data"] is None, "调用方常不看 ok 直接 (data or {}).get，不能塞数组"
    assert len(session.calls) == 1, "非对象响应是协议异常，不该重发"


def test_norm_non_object_json_drops_payload():
    res = common._norm(_Resp("plain text"))
    assert res == {"ok": False, "code": -2, "msg": "响应格式异常（非对象）",
                   "data": None}
    assert (res.get("data") or {}).get("anything") is None


def test_xunbao_roll_loop_stops_on_protocol_error():
    """非对象响应时服务端可能已扣骰：寻宝投骰循环必须和网络异常一样收手。"""
    src = (Path(common.__file__).parent / "cmcc_xunbao.py").read_text(encoding="utf-8")
    assert 'if code in ("-1", "-2"):' in src


@pytest.mark.parametrize("method", ["get", "post"])
def test_timeout_is_retried_and_labelled(method):
    session = _FakeSession(requests.exceptions.Timeout("read timed out"))
    res = _call(method, session, retries=1)
    assert res["ok"] is False
    assert res["code"] == -1
    assert "超时" in res["msg"]
    assert len(session.calls) == 2, "超时保持原有重试次数"


def test_connection_error_is_labelled():
    session = _FakeSession(requests.exceptions.ConnectionError("refused"))
    res = common.api_get(session, "https://example.invalid/x", retries=0)
    assert res["code"] == -1
    assert "连接" in res["msg"]
    assert len(session.calls) == 1


def test_other_request_exception_keeps_network_label():
    session = _FakeSession(requests.exceptions.HTTPError("boom"))
    res = common.api_get(session, "https://example.invalid/x", retries=0)
    assert res["code"] == -1
    assert res["msg"].startswith("网络异常:")


@pytest.mark.parametrize("method", ["get", "post"])
def test_internal_error_returns_dict_without_retry(method):
    """调用方仍拿到 dict（不改契约），但内部错误不该重发。"""
    session = _FakeSession(RuntimeError("boom"))
    res = _call(method, session, retries=2)
    assert res["ok"] is False
    assert res["code"] == -1
    assert "内部错误" in res["msg"]
    assert len(session.calls) == 1


class _DeepJsonResp:
    """远端返回嵌套极深的 JSON：解析抛 RecursionError（不是 ValueError）。"""
    status_code = 200

    def json(self):
        import json
        return json.loads("[" * 200000)


def test_norm_deeply_nested_json_is_treated_as_invalid():
    r = common._norm(_DeepJsonResp())
    assert r["ok"] is False and r["code"] == -1


def test_notify_resp_ok_survives_deeply_nested_json():
    ok, _ = common._notify_resp_ok(_DeepJsonResp(), "pushplus")
    assert ok is True
