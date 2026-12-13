# -*- coding: utf-8 -*-
"""Linux 无头入口与 XDG 数据目录的纯 Python 单测（Windows 上同样可运行）。"""
import os
import threading
import urllib.request
from pathlib import Path

import pytest

import headless
from cmcc_platform import paths

APP_NAME = "中国移动自动签到"


def _fake_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    # Windows 的 expanduser 读 USERPROFILE，POSIX 读 HOME，两个都改才稳定。
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def test_data_dir_uses_xdg_data_home(monkeypatch, tmp_path):
    code = tmp_path / "code"
    code.mkdir()
    monkeypatch.setattr(paths, "code_dir", lambda: code)
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert paths.data_dir() == tmp_path / "xdg" / APP_NAME


def test_data_dir_defaults_to_local_share(monkeypatch, tmp_path):
    code = tmp_path / "code"
    code.mkdir()
    home = _fake_home(monkeypatch, tmp_path)
    monkeypatch.setattr(paths, "code_dir", lambda: code)
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert paths.data_dir() == home / ".local" / "share" / APP_NAME


@pytest.mark.parametrize("legacy", ["gui_data", "configs", "configs_fj", "configs_bass", "configs_luck"])
def test_data_dir_keeps_legacy_layout(monkeypatch, tmp_path, legacy):
    code = tmp_path / "code"
    (code / legacy).mkdir(parents=True)
    monkeypatch.setattr(paths, "code_dir", lambda: code)
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert paths.data_dir() == code


def test_data_dir_override_wins_and_expands_user(monkeypatch, tmp_path):
    home = _fake_home(monkeypatch, tmp_path)
    monkeypatch.setattr(paths, "code_dir", lambda: tmp_path / "code")
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.setenv("CMCC_DATA_DIR", "~/自定义数据")
    assert paths.data_dir() == home / "自定义数据"


def test_data_dir_macos_and_windows(monkeypatch, tmp_path):
    code = tmp_path / "code"
    code.mkdir()
    home = _fake_home(monkeypatch, tmp_path)
    monkeypatch.setattr(paths, "code_dir", lambda: code)
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    assert paths.data_dir() == home / "Library" / "Application Support" / APP_NAME
    monkeypatch.setattr(paths.sys, "platform", "win32")
    assert paths.data_dir() == code


def test_code_dir_follows_frozen_executable(monkeypatch, tmp_path):
    exe = tmp_path / "app" / "cmcc-console"
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(paths.sys, "executable", str(exe))
    assert paths.code_dir() == exe.parent
    monkeypatch.delattr(paths.sys, "frozen", raising=False)
    assert paths.code_dir() == Path(paths.__file__).resolve().parent.parent


def test_headless_rejects_remote_without_token(monkeypatch):
    for name in ("CMCC_DASH_TOKEN", "CMCC_DASH_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    for host in ("0.0.0.0", "192.168.1.10"):
        with pytest.raises(ValueError, match="token"):
            headless.load_config(host, 8765)
    # 回环地址不需要 token
    assert headless.load_config("127.0.0.1", 8765).remote is False
    assert headless.load_config("localhost", 8765).remote is False


def test_headless_remote_config_uses_trusted_authorities(monkeypatch):
    config = headless.load_config("0.0.0.0", 8765, token="secret",
                                  authorities=["nas.example:8765"])
    assert config.remote is True
    assert config.token == "secret"
    assert config.authorities == frozenset({"nas.example:8765"})


def test_headless_trusted_authorities_env(monkeypatch):
    monkeypatch.setenv("CMCC_DASH_TRUSTED_AUTHORITIES", "nas.example:8765, 10.0.0.5:8765")
    config = headless.load_config("0.0.0.0", 8765, token="secret")
    assert config.authorities == frozenset({"nas.example:8765", "10.0.0.5:8765"})


def test_headless_default_port_reads_env(monkeypatch):
    monkeypatch.setenv("CMCC_DASH_PORT", "9001")
    assert headless.default_port() == 9001
    monkeypatch.setenv("CMCC_DASH_PORT", "not-a-port")
    assert headless.default_port() == 8765


def test_headless_data_dir_override(monkeypatch, tmp_path):
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.delenv("CMCC_DASHBOARD_DATA", raising=False)
    target = headless.configure_data_dir(str(tmp_path / "data"))
    try:
        assert target == tmp_path / "data" / "gui_data"
        assert target.is_dir()
        assert os.environ["CMCC_DATA_DIR"] == str(tmp_path / "data")
    finally:
        os.environ.pop("CMCC_DATA_DIR", None)
        os.environ.pop("CMCC_DASHBOARD_DATA", None)


def test_headless_respects_dashboard_data_env(monkeypatch, tmp_path):
    custom = tmp_path / "console"
    monkeypatch.setenv("CMCC_DASHBOARD_DATA", str(custom))
    assert headless.configure_data_dir() == custom
    assert custom.is_dir()


def test_headless_serves_console_and_stops():
    server = headless.build_server(headless.load_config("127.0.0.1", 0))
    port = server.server_address[1]
    stop = threading.Event()
    worker = threading.Thread(target=headless.serve, args=(server, stop), daemon=True)
    worker.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as resp:
            body = resp.read()
        assert resp.status == 200
        assert b"<html" in body.lower()
    finally:
        stop.set()
        worker.join(10)
    assert not worker.is_alive()
