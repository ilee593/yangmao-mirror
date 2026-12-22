# -*- coding: utf-8 -*-
"""2026年度通信人设互填暗号（bill26 match）离线测试。"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402
import cmcc_bill26  # noqa: E402
import cmcc_bill26_match as M  # noqa: E402
import run_all  # noqa: E402


def _info(key, phone, report_id, **kw):
    d = {"key": key, "phone": phone, "s": key, "referer": key,
         "reportId": report_id, "identityTag": "人设", "tickets": 4,
         "matchedToday": False, "inputUsed": 0, "inputLimit": 10,
         "pending": [], "success": [], "ok": True, "error": ""}
    d.update(kw)
    return d


def _match_ok(quota=True, tickets=5):
    return {"code": 0, "data": {"quota": {"matchedToday": quota}, "ticketCount": tickets,
                               "pendItems": [], "successItems": []}}


def test_pair_one_submits_both_directions_and_acks():
    calls = []

    def fake_post(s, referer, path, body=None, *, idem=""):
        calls.append((referer, path, body))
        if path == "/match":
            if referer == "a":
                return {"code": 0, "data": {"result": "PENDING"}}
            return {"code": 0, "data": {"result": "MATCHED", "eventId": "ev1"}}
        if path == "/ackEvent":
            return {"code": 0, "data": {}}
        if path == "/matchList":
            return _match_ok(True, 5)
        raise AssertionError(path)

    a = _info("a", "13800001234", "ridA")
    b = _info("b", "13800008000", "ridB")
    with mock.patch.object(cmcc_bill26, "_post", side_effect=fake_post):
        lines = M._pair_one(a, b, dry_run=False)
    joined = "\n".join(lines)
    assert "互填成功" in joined
    matches = [c for c in calls if c[1] == "/match"]
    assert [(c[0], c[2]) for c in matches] == [
        ("a", {"reportId": "ridB"}), ("b", {"reportId": "ridA"})]
    assert any(c[1] == "/ackEvent" and c[2] == {"eventId": "ev1"} for c in calls)
    assert a["matchedToday"] and b["matchedToday"]


def test_pair_one_skips_already_pending_direction():
    calls = []

    def fake_post(s, referer, path, body=None, *, idem=""):
        calls.append((referer, path, body))
        if path == "/match":
            return {"code": 0, "data": {"result": "MATCHED", "eventId": "e"}}
        if path == "/ackEvent" or path == "/matchList":
            return {"code": 0, "data": {"quota": {"matchedToday": True}, "ticketCount": 5}}
        raise AssertionError(path)

    a = _info("a", "13800001234", "ridA", pending=["ridB"])
    b = _info("b", "13800008000", "ridB")
    with mock.patch.object(cmcc_bill26, "_post", side_effect=fake_post):
        lines = M._pair_one(a, b, dry_run=False)
    matches = [c for c in calls if c[1] == "/match"]
    assert len(matches) == 1 and matches[0][0] == "b"
    assert any("互填成功" in x for x in lines)


def test_pair_one_dry_run_does_not_post():
    with mock.patch.object(cmcc_bill26, "_post") as post:
        lines = M._pair_one(_info("a", "13800001234", "ridA"),
                            _info("b", "13800008000", "ridB"), dry_run=True)
    post.assert_not_called()
    assert any("可互填" in x for x in lines)


def test_probe_reads_report_id_and_quota(tmp_path):
    conf = tmp_path / "1234.json"
    conf.write_text(json.dumps({"phone": "13800001234", "app_token": "JSESSIONID=x"}),
                    encoding="utf-8")

    def fake_post(s, referer, path, body=None, *, idem=""):
        if path == cmcc_bill26.P_PREPARE:
            return {"code": 0, "data": {"ticketCount": 3,
                                        "report": {"reportId": "abcd1234",
                                                   "identityTag": "到哪都要炫2GB"}}}
        if path == "/matchList":
            return {"code": 0, "data": {"quota": {"matchedToday": False, "inputUsed": 1,
                                                  "inputLimit": 10}, "ticketCount": 3}}
        raise AssertionError(path)

    with mock.patch.object(M, "known_dead", return_value=False), \
            mock.patch.object(cmcc_bill26, "exchange_session", return_value=("s", "ref")), \
            mock.patch.object(cmcc_bill26, "_post", side_effect=fake_post):
        info = M._probe(conf)
    assert info["ok"] and info["reportId"] == "abcd1234"
    assert info["identityTag"] == "到哪都要炫2GB" and info["tickets"] == 3
    assert info["inputUsed"] == 1 and info["matchedToday"] is False


def test_run_skips_with_fewer_than_two_accounts():
    assert "少于 2 个" in M.run(confs=[Path("only.json")])[0]


def test_run_pairs_pending_first_then_remaining():
    confs = [Path(f"{x}.json") for x in ("a", "b", "c", "d")]
    probe_map = {
        "a.json": _info("a", "13800001234", "ridA", pending=["ridC"]),
        "b.json": _info("b", "13800008000", "ridB"),
        "c.json": _info("c", "13900005678", "ridC"),
        "d.json": _info("d", "13800138000", "ridD"),
    }
    pairs = []

    def fake_pair(a, b, dry):
        pairs.append((a["key"], b["key"]))
        return [f"{a['key']}-{b['key']}"]

    def fake_probe(conf):
        return dict(probe_map[conf.name])

    with mock.patch.object(M, "_probe", side_effect=fake_probe), \
            mock.patch.object(M, "_pair_one", side_effect=fake_pair):
        M.run(confs=confs)
    assert pairs == [("a", "c"), ("b", "d")]


def test_run_skips_already_matched_accounts():
    confs = [Path("a.json"), Path("b.json"), Path("c.json")]
    infos = {
        "a.json": _info("a", "13800001234", "ridA"),
        "b.json": _info("b", "13800008000", "ridB", matchedToday=True),
        "c.json": _info("c", "13900005678", "ridC", matchedToday=True),
    }
    pairs = []
    with mock.patch.object(M, "_probe", side_effect=lambda c: dict(infos[c.name])), \
            mock.patch.object(M, "_pair_one",
                              side_effect=lambda a, b, d: pairs.append((a, b)) or []):
        lines = M.run(confs=confs)
    assert pairs == []
    assert any("没有可互填的账号对" in x for x in lines)


def test_incompatible_personas_are_not_submitted():
    confs = [Path("a.json"), Path("b.json")]
    infos = {
        "a.json": _info("a", "13800001234", "ridA", identityTag="到哪都要炫2GB",
                         myTag="NNHH", seekingTag="HNNN", seekingTagName="天选靓号持有人"),
        "b.json": _info("b", "13800008000", "ridB", identityTag="到哪都要炫2GB",
                         myTag="NNHH", seekingTag="HNNN", seekingTagName="天选靓号持有人"),
    }
    with mock.patch.object(M, "_probe", side_effect=lambda c: dict(infos[c.name])), \
            mock.patch.object(M, "_pair_one") as pair:
        lines = M.run(confs=confs)
    pair.assert_not_called()
    assert any("互补" in x for x in lines)


def test_compatible_personas_are_paired():
    confs = [Path("a.json"), Path("b.json")]
    infos = {
        "a.json": _info("a", "13800001234", "ridA", identityTag="到哪都要炫2GB",
                         myTag="NNHH", seekingTag="HNNN"),
        "b.json": _info("b", "13800008000", "ridB", identityTag="天选靓号持有人",
                         myTag="HNNN", seekingTag="NNHH"),
    }
    pairs = []
    with mock.patch.object(M, "_probe", side_effect=lambda c: dict(infos[c.name])), \
            mock.patch.object(M, "_pair_one",
                              side_effect=lambda a, b, d: pairs.append((a["key"], b["key"])) or []):
        M.run(confs=confs)
    assert pairs == [("a", "b")]


def test_run_all_bill26_match_subprocess():
    fake = SimpleNamespace(returncode=0, stdout="互填成功", stderr="")
    with mock.patch.object(run_all.subprocess, "run", return_value=fake) as run:
        result = run_all.run_bill26_match(dry_run=False)
    assert result and result[0][0] == "bill26_match" and result[0][2] is True
    cmd = run.call_args.args[0]
    assert any("cmcc_bill26_match.py" in str(x) for x in cmd)
