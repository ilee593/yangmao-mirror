# -*- coding: utf-8 -*-
"""策略/全局设置的并发保存与损坏文件处理。

两个问题：
  1. save_policy / save_global_settings 原来是「读整份 → 改 → 写回」但没走
     update_json 的跨进程文件锁，两个保存读到同一快照时后写的会覆盖先写的；
  2. 读取时「文件不存在」和「JSON 解析失败」共用默认值回退，随后保存会用
     默认值把损坏但可能可恢复的文件静默覆盖掉。
"""
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离真实全局配置（见 tests/_guard.py）
import common  # noqa: E402

BROKEN = '{ "bass": {"feed": 3}, 坏'


def _patch_policy(tmp_path, monkeypatch):
    path = tmp_path / "policy.json"
    monkeypatch.setattr(common, "POLICY_FILE", path)
    return path


def _patch_settings(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(common, "GLOBAL_SETTINGS_FILE", path)
    return path


def test_reading_corrupt_policy_falls_back_without_backup_spam(tmp_path, monkeypatch):
    """只读不备份：控制台每次轮询都读策略，坏文件不能被备份成成百上千份。"""
    path = _patch_policy(tmp_path, monkeypatch)
    path.write_text(BROKEN, encoding="utf-8")

    for _ in range(5):
        assert common.load_policy()["bass"]["feed"] == 0     # 回退默认值，行为不变

    assert list(tmp_path.glob("policy.json.corrupt-*")) == []
    assert path.read_text(encoding="utf-8") == BROKEN        # 原文件未被动过


def test_save_over_corrupt_policy_keeps_backup(tmp_path, monkeypatch):
    path = _patch_policy(tmp_path, monkeypatch)
    path.write_text(BROKEN, encoding="utf-8")

    merged = common.save_policy({"luck": False})

    assert merged["luck"] is False
    assert json.loads(path.read_text(encoding="utf-8"))["luck"] is False
    backups = list(tmp_path.glob("policy.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == BROKEN


def test_corrupt_settings_is_backed_up(tmp_path, monkeypatch):
    path = _patch_settings(tmp_path, monkeypatch)
    path.write_text("not json at all", encoding="utf-8")

    assert common.load_global_settings() == {}
    assert list(tmp_path.glob("settings.json.corrupt-*")) == []

    common.save_global_settings({"k": 1})
    backups = list(tmp_path.glob("settings.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "not json at all"


def test_backup_failure_aborts_write_and_keeps_original(tmp_path, monkeypatch):
    path = _patch_policy(tmp_path, monkeypatch)
    path.write_text(BROKEN, encoding="utf-8")
    real_write = Path.write_bytes

    def deny_backup(self, data):
        if ".corrupt-" in self.name:
            raise PermissionError("disk full")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", deny_backup)
    with pytest.raises(OSError):
        common.save_policy({"luck": False})
    assert path.read_text(encoding="utf-8") == BROKEN    # 唯一副本没被默认值覆盖


def test_policy_merge_order_matches_legacy(tmp_path, monkeypatch):
    """文件里 bass 是标量、补丁给 {"bass": {"feed": 3}}：旧顺序只留补丁里的字段。"""
    path = _patch_policy(tmp_path, monkeypatch)
    path.write_text('{"bass": 1}', encoding="utf-8")
    expected = common._deep_merge(common._deep_merge(common.POLICY_DEFAULT, {"bass": 1}),
                                  {"bass": {"feed": 3}})
    merged = common.save_policy({"bass": {"feed": 3}})
    merged.pop("updated"); expected.pop("updated", None)
    assert merged == expected


def test_missing_file_does_not_create_backup(tmp_path, monkeypatch):
    path = _patch_policy(tmp_path, monkeypatch)
    assert common.load_policy()["luck"] is True
    assert not path.exists()
    assert list(tmp_path.glob("*.corrupt-*")) == []


def test_non_object_policy_is_treated_as_corrupt(tmp_path, monkeypatch):
    path = _patch_policy(tmp_path, monkeypatch)
    path.write_text('["oops"]', encoding="utf-8")

    assert common.load_policy()["luck"] is True
    common.save_policy({"luck": False})
    assert len(list(tmp_path.glob("policy.json.corrupt-*"))) == 1


def _race_two_saves(monkeypatch, save, first, second):
    """让两次保存同时读到同一快照；有锁时第二次必须读到第一次的结果。

    旧实现（无锁）下两个线程都会带着同一份快照写回，先写的字段被覆盖。
    """
    real_load = common._load_state_json
    barrier = threading.Barrier(2)

    def slow_load(path, default=None, **kw):
        obj = real_load(path, default, **kw)
        try:
            barrier.wait(timeout=0.5)   # 有锁时第二个线程读不到，超时后继续
        except threading.BrokenBarrierError:
            pass
        return obj

    monkeypatch.setattr(common, "_load_state_json", slow_load)
    errors = []

    def worker(patch):
        try:
            save(patch)
        except BaseException as e:      # noqa: BLE001  线程里的异常要带回主线程
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(first,)),
               threading.Thread(target=worker, args=(second,))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors, errors


def test_concurrent_policy_saves_keep_both_fields(tmp_path, monkeypatch):
    path = _patch_policy(tmp_path, monkeypatch)
    _race_two_saves(monkeypatch, common.save_policy,
                    {"luck": False}, {"coupon_world": False})

    pol = json.loads(path.read_text(encoding="utf-8"))
    assert pol["luck"] is False
    assert pol["coupon_world"] is False
    assert pol["xunbao"] is True          # 没动的字段保持默认
    assert pol["updated"]                 # 返回/落盘的完整策略仍带时间戳


def test_concurrent_settings_saves_keep_both_fields(tmp_path, monkeypatch):
    path = _patch_settings(tmp_path, monkeypatch)
    _race_two_saves(monkeypatch, common.save_global_settings,
                    {"bark_url": "https://bark/x"}, {"pushplus_token": "abc123"})

    st = json.loads(path.read_text(encoding="utf-8"))
    assert st["bark_url"] == "https://bark/x"
    assert st["pushplus_token"] == "abc123"
