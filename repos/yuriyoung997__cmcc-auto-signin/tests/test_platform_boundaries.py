# -*- coding: utf-8 -*-
"""平台适配层边界与异常测试。

全部使用临时目录 + mock：不写项目数据、不发真实网络请求、不注册任何系统任务。
覆盖 paths / process / scheduler / webauth / common.file_lock 的边界行为。
"""
import ast
import json
import multiprocessing
import os
import plistlib
import re
import signal
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

import common
import webauth
from cmcc_platform import current, paths
from cmcc_platform.process import NO_WINDOW, popen_task, pythonw, terminate
from cmcc_platform.scheduler import (
    LaunchdScheduler,
    SystemdScheduler,
    WindowsScheduler,
    launchd_plist,
    sched_start,
    systemd_units,
    valid_hhmm,
)

# 固定的任务清单，与 dashboard.SCHED_DEF 同构；不导入 dashboard 以免引入 GUI 依赖。
DEFS = {
    "morning": ("MobileMorning", "run_morning.bat", "daily", ""),
    "daily": ("MobileDailyReward", "run_daily_reward.bat", "hourly", ""),
    "mail": ("MobileMailWatch", "run_mail_watch.bat", "10m", ""),
}


# ---------------------------------------------------------------- paths

def test_data_dir_chinese_space_override(monkeypatch, tmp_path):
    """CMCC_DATA_DIR 覆盖生效，且中文/空格路径原样保留。"""
    custom = tmp_path / "中国移动 数据 目录"
    monkeypatch.setenv("CMCC_DATA_DIR", str(custom))
    monkeypatch.setattr(paths, "code_dir", lambda: tmp_path / "不应被使用")
    result = paths.data_dir()
    assert result == custom.resolve()
    assert "中国移动" in str(result)
    assert " " in str(result)


def test_data_dir_override_wins_over_legacy(monkeypatch, tmp_path):
    """旧数据目录存在时，显式 CMCC_DATA_DIR 仍然优先。"""
    legacy = tmp_path / "old"
    legacy.mkdir()
    (legacy / "gui_data").mkdir()
    monkeypatch.setattr(paths, "code_dir", lambda: legacy)
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setenv("CMCC_DATA_DIR", str(tmp_path / "覆盖 数据"))
    assert paths.data_dir() == (tmp_path / "覆盖 数据").resolve()


def test_data_dir_legacy_reused_on_linux(monkeypatch, tmp_path):
    """Linux 下旧数据目录含历史标志目录时继续沿用（不迁到 XDG）。"""
    legacy = tmp_path / "旧 数据"
    legacy.mkdir()
    (legacy / "configs_fj").mkdir()
    monkeypatch.setattr(paths, "code_dir", lambda: legacy)
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert paths.data_dir() == legacy


def test_data_dir_darwin_and_xdg_fallback(monkeypatch, tmp_path):
    """无旧数据时 darwin 用 Application Support，linux 用 XDG_DATA_HOME。"""
    monkeypatch.setattr(paths, "code_dir", lambda: tmp_path / "code")
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(paths.sys, "platform", "darwin")
    assert paths.data_dir() == (
        tmp_path / "Library" / "Application Support" / "中国移动自动签到"
    )
    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg 数据"))
    assert paths.data_dir() == (tmp_path / "xdg 数据") / "中国移动自动签到"
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert paths.data_dir() == (
        tmp_path / ".local" / "share" / "中国移动自动签到"
    )


def test_data_dir_override_expands_user(monkeypatch, tmp_path):
    """CMCC_DATA_DIR 里的 ~ 应展开为当前用户目录。"""
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CMCC_DATA_DIR", "~/中国移动 数据")
    assert paths.data_dir() == (tmp_path / "中国移动 数据").resolve()


def test_dashboard_paths_frozen_windows_and_overrides(monkeypatch, tmp_path):
    exe = tmp_path / "portable" / "cmcc.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.delenv("CMCC_DASHBOARD_DATA", raising=False)
    assert paths.dashboard_data_dir() == exe.parent / "gui_data"
    monkeypatch.setenv("CMCC_DATA_DIR", str(tmp_path / "persistent"))
    assert paths.dashboard_data_dir() == tmp_path / "persistent" / "gui_data"
    monkeypatch.setenv("CMCC_DASHBOARD_DATA", str(tmp_path / "console"))
    assert paths.dashboard_data_dir() == tmp_path / "console"


# ---------------------------------------------------------------- process

def test_pythonw_prefers_sibling_and_falls_back(monkeypatch, tmp_path):
    """非冻结模式：优先同目录 pythonw.exe，不存在则回退 sys.executable。"""
    exe = tmp_path / "python.exe"
    exe.touch()
    pyw = tmp_path / "pythonw.exe"
    pyw.touch()
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert pythonw() == str(pyw)
    pyw.unlink()
    assert pythonw() == str(exe)


def test_pythonw_frozen_uses_which_without_bundled_exe(monkeypatch):
    """冻结模式：只从 PATH 找解释器，避免用回 exe 自身。"""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        "cmcc_platform.process.shutil.which",
        lambda name: "/usr/bin/pythonw" if name == "pythonw" else None,
    )
    assert pythonw() == "/usr/bin/pythonw"


def test_pythonw_frozen_derives_pythonw_from_python(monkeypatch, tmp_path):
    """冻结模式找不到 pythonw 时，用 python 同目录的 pythonw.exe。"""
    exe = tmp_path / "python"
    exe.touch()
    pyw = tmp_path / "pythonw.exe"
    pyw.touch()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        "cmcc_platform.process.shutil.which",
        lambda name: str(exe) if name == "python" else None,
    )
    assert pythonw() == str(pyw)


def test_terminate_windows_taskkill_and_fallback():
    """Windows 分支优先 taskkill /T /F，失败时直接 kill。"""
    proc = mock.Mock(pid=4242)
    with mock.patch("cmcc_platform.process.subprocess.run") as run:
        terminate(proc, windows=True)
    run.assert_called_once()
    assert run.call_args.args[0][:2] == ["taskkill", "/PID"]
    assert "4242" in run.call_args.args[0]
    proc.kill.assert_not_called()

    with mock.patch(
        "cmcc_platform.process.subprocess.run", side_effect=OSError("boom")
    ):
        terminate(proc, windows=True)
    proc.kill.assert_called_once()


def test_terminate_unix_kills_after_timeout():
    """Unix 子进程超时后先 terminate，再 kill。"""
    proc = mock.Mock()
    proc.wait.side_effect = [subprocess.TimeoutExpired("child", 1), 0]
    terminate(proc, windows=False, timeout=1)
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    assert proc.wait.call_count == 2


def test_popen_task_preserves_windows_flags_and_creates_unix_session():
    with mock.patch("cmcc_platform.process.subprocess.Popen") as popen:
        assert popen_task(["task"], windows=True, stdout=subprocess.PIPE) is popen.return_value
        popen.assert_called_once_with(["task"], creationflags=NO_WINDOW, stdout=subprocess.PIPE)
        popen.reset_mock()
        assert popen_task(["task"], windows=False, stdout=subprocess.PIPE) is popen.return_value
        popen.assert_called_once_with(["task"], start_new_session=True, stdout=subprocess.PIPE)


def test_terminate_unix_group_escalates_even_when_leader_exits():
    proc = mock.Mock(pid=4242)
    proc.poll.return_value = 0
    with mock.patch("cmcc_platform.process.os.killpg", create=True) as killpg, \
            mock.patch.object(signal, "SIGKILL", 9, create=True), \
            mock.patch("cmcc_platform.process.time.monotonic", side_effect=[10, 10.5, 11]), \
            mock.patch("cmcc_platform.process.time.sleep") as sleep:
        terminate(proc, timeout=1, windows=False, process_group=True)
    assert killpg.call_args_list == [mock.call(4242, signal.SIGTERM), mock.call(4242, 0),
                                     mock.call(4242, 0), mock.call(4242, 9)]
    sleep.assert_called_once_with(0.1)
    proc.wait.assert_called_once_with(timeout=1)
    proc.kill.assert_not_called()


def test_terminate_unix_group_stops_when_group_is_gone():
    proc = mock.Mock(pid=4242)
    with mock.patch("cmcc_platform.process.os.killpg", side_effect=[None, ProcessLookupError],
                    create=True) as killpg:
        terminate(proc, windows=False, process_group=True)
    assert killpg.call_args_list == [mock.call(4242, signal.SIGTERM), mock.call(4242, 0)]
    proc.wait.assert_called_once_with(timeout=5)


def test_terminate_unix_group_wait_is_bounded():
    proc = mock.Mock(pid=4242)
    proc.wait.side_effect = subprocess.TimeoutExpired("child", 5)
    with mock.patch("cmcc_platform.process.os.killpg", side_effect=[None, ProcessLookupError],
                    create=True):
        terminate(proc, windows=False, process_group=True)   # 不抛、不挂
    proc.wait.assert_called_once_with(timeout=5)


def test_terminate_windows_kills_child_when_taskkill_fails():
    proc = mock.Mock(pid=4242)
    proc.poll.return_value = None
    with mock.patch("cmcc_platform.process.subprocess.run",
                    return_value=mock.Mock(returncode=128)):
        terminate(proc, windows=True)
    proc.kill.assert_called_once()

    proc = mock.Mock(pid=4242)
    proc.poll.return_value = 1               # 已经退出：不再 kill
    with mock.patch("cmcc_platform.process.subprocess.run",
                    return_value=mock.Mock(returncode=128)):
        terminate(proc, windows=True)
    proc.kill.assert_not_called()


# ---------------------------------------------------------------- scheduler

@pytest.mark.parametrize(
    "value",
    [None, "", "24:00", "12:60", "1:2", "10:00;evil", "10:00'", "09:0a", 123,
     " 25:00 "],
)
def test_valid_hhmm_rejects_invalid(value):
    assert valid_hhmm(value) is False


@pytest.mark.parametrize(
    # 首尾空白会被 strip，因此 "10:00\n" 仍视为合法输入。
    "value", ["00:00", "23:59", " 7:05 ", "9:05", "10:00\n"]
)
def test_valid_hhmm_accepts_valid(value):
    assert valid_hhmm(value) is True


def test_register_script_rejects_injection_and_unknown_kind():
    scheduler = WindowsScheduler(DEFS, "C:/base", "pythonw")
    with pytest.raises(ValueError):
        scheduler.register_script("no-such", "10:00")
    with pytest.raises(ValueError):
        scheduler.register_script("morning", "10:00; calc.exe")
    with pytest.raises(ValueError):
        scheduler.register_script("morning", "10:00'")
    with pytest.raises(ValueError):
        scheduler.unregister_script("../morning")


def test_windows_script_escapes_chinese_space_and_quotes():
    """PowerShell 单引号里的 ' 必须翻倍；中文与空格原样保留。"""
    base = "C:/中国移动 数据/O'Brien"
    interpreter = "C:/Python O'Brien/pythonw.exe"
    scheduler = WindowsScheduler(DEFS, base, interpreter)
    name, script = scheduler.register_script("morning", "09:30")
    assert name == "MobileMorning"
    assert "中国移动 数据" in script
    assert "-Execute 'C:/Python O''Brien/pythonw.exe'" in script
    wd = str(Path(base)).replace("'", "''")
    assert "-WorkingDirectory '" + wd + "'" in script
    # 未转义的单引号会导致注入；这里全部成对出现（Execute / Argument×2 / WorkingDirectory）。
    assert script.count("O''Brien") == 4


def test_windows_query_and_unregister_scripts_are_escaped():
    scheduler = WindowsScheduler(DEFS, "C:/O'Brien", "pythonw")
    assert "O''Brien" not in scheduler.query_script()  # 仅任务名入列
    unreg = scheduler.unregister_script("daily")
    assert "-TaskName 'MobileDailyReward'" in unreg
    all_script = scheduler.unregister_all_script()
    assert "'MobileMorning','MobileDailyReward','MobileMailWatch'" in all_script


def test_windows_query_parses_json_from_mocked_process():
    """query 只解析 stdout，不触碰系统；进程调用全部 mock。"""
    scheduler = WindowsScheduler(DEFS, "C:/base", "pythonw")
    payload = [{"name": "MobileMorning", "state": "Ready", "code": 0}]
    proc = mock.Mock(stdout=json.dumps(payload).encode("utf-8"))
    with mock.patch(
        "cmcc_platform.scheduler.subprocess.run", return_value=proc
    ) as run:
        assert scheduler.query() == payload
    assert run.call_args.kwargs["check"] is True


def test_launchd_plist_preserves_chinese_space_paths():
    base = "/tmp/中国移动 数据"
    argv = [
        str(Path(base) / "python 3"),
        str(Path(base) / "run 签到.py"),
        "参数 with space",
    ]
    data = plistlib.loads(
        launchd_plist("cmcc.签到", argv, base, "daily", "08:05")
    )
    assert data["ProgramArguments"] == argv
    assert data["WorkingDirectory"] == base
    assert data["StartCalendarInterval"] == {"Hour": 8, "Minute": 5}


def test_launchd_plist_intervals_and_invalid_time():
    with pytest.raises(ValueError):
        launchd_plist("cmcc.mail", ["python"], "/tmp", "10m", "99:99")
    data = plistlib.loads(
        launchd_plist("cmcc.mail", ["python"], "/tmp", "90m", "00:00")
    )
    assert len(data["StartCalendarInterval"]) == 16
    assert data["StartCalendarInterval"][1] == {"Hour": 1, "Minute": 30}


def test_systemd_unit_escapes_chinese_space_quotes_and_specifiers():
    base = "/opt/中国移动 数据"
    argv = ["/opt/中国移动 数据/py", "a%$'\"b\\c"]
    service, timer = systemd_units(argv, base, "daily", "08:05")
    assert 'WorkingDirectory="/opt/中国移动 数据"' in service
    assert '"a%%$$' in service
    assert '\\"b\\\\c"' in service
    assert "OnCalendar=*-*-* 08:05:00" in timer
    assert "Persistent=true" in timer
    assert "OnCalendar=*-*-* 00:10:00" in systemd_units(
        ["python"], "/tmp", "10m", "00:00"
    )[1]


@pytest.mark.parametrize("bad", ["a\nb", "a\rb", "a\0b"])
def test_systemd_unit_rejects_control_chars(bad):
    with pytest.raises(ValueError):
        systemd_units(["python", bad], "/tmp", "daily", "08:05")


def test_systemd_unit_rejects_invalid_time():
    with pytest.raises(ValueError):
        systemd_units(["python"], "/tmp", "daily", "24:00")


def test_sched_start_invalid_input_passthrough():
    """sched_start 对无法解析的输入原样返回（调用方已先校验）。"""
    assert sched_start("not-a-time") == "not-a-time"
    result = sched_start("25:99")
    import re
    assert re.fullmatch(r"\d{2}:\d{2}", result)


@pytest.mark.parametrize(
    "platform,cls",
    [
        ("win32", WindowsScheduler),
        ("darwin", LaunchdScheduler),
        ("linux", SystemdScheduler),
        ("linux2", SystemdScheduler),
    ],
)
def test_current_factory_selects_platform(platform, cls):
    with mock.patch("sys.platform", platform):
        instance = current(DEFS, "/tmp/base", "python")
    assert isinstance(instance, cls)
    assert instance.base == Path("/tmp/base")


def test_current_factory_rejects_unsupported_platform():
    with mock.patch("sys.platform", "cygwin"):
        with pytest.raises(NotImplementedError):
            current(DEFS, "/tmp/base", "python")


def test_launchd_register_mocks_launchctl(tmp_path, monkeypatch):
    """launchd 注册只写临时 plist，launchctl 调用全部 mock。"""
    base = tmp_path / "中国移动 数据"
    agents = tmp_path / "LaunchAgents"
    monkeypatch.setattr("cmcc_platform.scheduler.data_dir", lambda: base)
    scheduler = LaunchdScheduler(DEFS, base, "/usr/bin/python3")
    monkeypatch.setattr(
        LaunchdScheduler, "directory", property(lambda self: agents)
    )
    # 在 Windows 上模拟 darwin：os.getuid 仅用于拼 launchctl 参数，不影响被测逻辑。
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    with mock.patch("cmcc_platform.scheduler.subprocess.run") as run:
        scheduler.register("daily", "06:00")
    plist_path = agents / "cmcc.daily.plist"
    assert plist_path.exists()
    data = plistlib.loads(plist_path.read_bytes())
    assert data["WorkingDirectory"] == str(base)
    assert (base / "logs").is_dir()
    assert run.call_count >= 1
    assert run.call_args_list[-1].args[0][0] == "launchctl"


def test_systemd_register_mocks_systemctl(tmp_path, monkeypatch):
    """systemd 注册只写临时 unit，systemctl 调用全部 mock。"""
    base = tmp_path / "中国移动 数据"
    units = tmp_path / "units"
    monkeypatch.setattr("cmcc_platform.scheduler.data_dir", lambda: base)
    scheduler = SystemdScheduler(DEFS, base, "/usr/bin/python3")
    monkeypatch.setattr(SystemdScheduler, "directory", property(lambda self: units))
    with mock.patch("cmcc_platform.scheduler.subprocess.run") as run:
        scheduler.register("mail", "00:00")
    service = (units / "cmcc.mail.service").read_text(encoding="utf-8")
    timer = (units / "cmcc.mail.timer").read_text(encoding="utf-8")
    assert "中国移动 数据" in service
    assert "mail_watch.py" in service
    # 非 daily 任务的起始时刻由 sched_start() 按当前时间算，故只校验条数。
    assert timer.count("OnCalendar=") == 144
    assert "Persistent=false" in timer
    assert (base / "logs").is_dir()
    assert run.call_args_list
    assert all(call.args[0][0] == "systemctl" for call in run.call_args_list)


def test_systemd_unregister_removes_units_and_rejects_traversal(
    tmp_path, monkeypatch
):
    units = tmp_path / "units"
    units.mkdir()
    scheduler = SystemdScheduler(DEFS, tmp_path, "python3")
    monkeypatch.setattr(SystemdScheduler, "directory", property(lambda self: units))
    (units / "cmcc.mail.timer").write_text("timer", encoding="utf-8")
    (units / "cmcc.mail.service").write_text("service", encoding="utf-8")
    with mock.patch("cmcc_platform.scheduler.subprocess.run") as run:
        scheduler.unregister("mail")
    assert not (units / "cmcc.mail.timer").exists()
    assert not (units / "cmcc.mail.service").exists()
    assert any("disable" in call.args[0] for call in run.call_args_list)
    with pytest.raises(ValueError):
        scheduler.unregister("../bad")


def test_unix_query_mocks_system_commands(tmp_path, monkeypatch):
    """Unix query 只读取临时 unit，状态查询走 mock。"""
    units = tmp_path / "units"
    units.mkdir()
    scheduler = SystemdScheduler(DEFS, tmp_path, "python3")
    monkeypatch.setattr(SystemdScheduler, "directory", property(lambda self: units))
    (units / "cmcc.morning.timer").write_text("timer", encoding="utf-8")
    proc = mock.Mock(returncode=0, stdout="")
    with mock.patch("cmcc_platform.scheduler.subprocess.run", return_value=proc):
        result = scheduler.query()
    assert result == [
        {"state": "Ready", "at": "", "next": None, "last": None, "code": None,
         "name": "MobileMorning"}
    ]


# ---------------------------------------------------------------- webauth

def test_create_token_exclusive_with_chinese_path(tmp_path):
    target = tmp_path / "中国移动 数据" / "token 文件"
    token = webauth.create_token(target)
    assert token
    assert target.read_text(encoding="utf-8") == token
    assert target.parent.is_dir()
    with pytest.raises(FileExistsError):
        webauth.create_token(target)
    assert target.read_text(encoding="utf-8") == token


def test_create_token_cleans_up_on_write_failure(tmp_path):
    """写入失败时清理已创建的文件；with 正常关闭 fd 后 unlink 才能成功。"""
    target = tmp_path / "token"
    with mock.patch("webauth.secrets.token_urlsafe", return_value=object()):
        with pytest.raises(TypeError):
            webauth.create_token(target)
    assert not target.exists()


def test_verify_token_type_and_encoding_edges():
    assert webauth.verify_token("abc", "abc")
    assert not webauth.verify_token("abc", "ABC")
    assert not webauth.verify_token("abc", b"abc")
    assert not webauth.verify_token(b"abc", "abc")
    assert not webauth.verify_token(None, "abc")
    assert not webauth.verify_token("abc", None)
    assert not webauth.verify_token("", "")
    assert webauth.verify_token("口令牌", "口令牌")


def test_valid_host_origin_rejects_tricks():
    trusted = {"example.com", "example.com:443"}
    assert webauth.valid_host_origin("example.com", None, trusted)
    assert webauth.valid_host_origin("EXAMPLE.COM", "HTTPS://EXAMPLE.COM", trusted)
    assert webauth.valid_host_origin("example.com:443", "https://example.com:443", trusted)
    assert not webauth.valid_host_origin("", None, trusted)
    assert not webauth.valid_host_origin("evil.example", None, trusted)
    assert not webauth.valid_host_origin("example.com", "ftp://example.com", trusted)
    assert not webauth.valid_host_origin("example.com", "https://example.com/path", trusted)
    assert not webauth.valid_host_origin("example.com", "https://example.com?q=1", trusted)
    assert not webauth.valid_host_origin("example.com", "https://example.com#f", trusted)
    assert not webauth.valid_host_origin("example.com", "https://user@example.com", trusted)
    assert not webauth.valid_host_origin("example.com", "https://user:pw@example.com", trusted)


def test_bind_policy_ipv6_and_localhost():
    assert webauth.bind_policy("::1", None)
    assert webauth.bind_policy("[::1]", None)
    assert webauth.bind_policy("LOCALHOST", None)
    with pytest.raises(ValueError):
        webauth.bind_policy("0.0.0.0", "")
    assert webauth.bind_policy("0.0.0.0", "token")


# ---------------------------------------------------------------- file_lock

def test_business_modules_leave_file_lock_primitives_to_platform():
    root = Path(__file__).resolve().parents[1]
    for path in (root / "common.py", root / "run_all.py", *root.glob("cmcc_*.py")):
        assert not re.search(r"\b(?:msvcrt|fcntl)\b", path.read_text(encoding="utf-8")), path


@pytest.mark.parametrize("spec_path", [
    "签到领福利.spec",
    "packaging/macos/签到领福利.spec",
    "packaging/linux/cmcc-console.spec",
])
def test_refactored_modules_are_included_in_frozen_bundle(spec_path):
    root = Path(__file__).resolve().parents[1]
    spec = ast.parse((root / spec_path).read_text(encoding="utf-8"))
    hidden_imports = next(
        node.value for node in spec.body if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "hiddenimports" for target in node.targets)
    )
    assert {"cmcc_platform.filelock", "stats_store", "task_runner"} <= set(ast.literal_eval(hidden_imports))


def test_windows_release_stages_refactored_disk_modules():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert '"stats_store.py"' in workflow
    assert '"task_runner.py"' in workflow
    assert 'Get-ChildItem -Path "cmcc_platform" -Filter "*.py" -File' in workflow


def _try_lock_with_timeout(path, timeout, queue):
    """子进程：尝试拿锁，把结果放回队列。"""
    try:
        with common.file_lock(path, timeout=timeout):
            queue.put(("acquired", None))
    except BaseException as exc:  # noqa: BLE001 - 跨进程屏障，原样回传
        queue.put(("error", (type(exc).__name__, str(exc))))


def test_file_lock_timeout_across_processes(tmp_path):
    """锁被占用时应超时并抛 TimeoutError，而不是无限等待。"""
    ctx = multiprocessing.get_context()
    path = tmp_path / "state.json"
    queue = ctx.Queue()
    with common.file_lock(path, timeout=10):
        worker = ctx.Process(target=_try_lock_with_timeout, args=(path, 0.5, queue))
        worker.start()
        status, payload = queue.get(timeout=15)
        worker.join(15)
    assert worker.exitcode == 0
    assert status == "error"
    assert payload[0] == "TimeoutError"
    assert "state.json.lock" in payload[1]


def _increment_with_lock(path, times, queue):
    """子进程：在文件锁保护下读-改-写，模拟多进程并发。"""
    try:
        for _ in range(times):
            with common.file_lock(path, timeout=15):
                data = common.load_json(path, {"n": 0})
                data["n"] = int(data.get("n", 0)) + 1
                common.atomic_write_json(path, data)
        queue.put(("ok", None))
    except BaseException as exc:  # noqa: BLE001 - 跨进程屏障，原样回传
        queue.put(("error", repr(exc)))


def test_file_lock_cross_process_no_lost_updates(tmp_path):
    """4 个进程各加 10 次，总数应为 40（不能丢更新）。"""
    ctx = multiprocessing.get_context()
    path = tmp_path / "counter.json"
    queue = ctx.Queue()
    workers = [
        ctx.Process(target=_increment_with_lock, args=(path, 10, queue))
        for _ in range(4)
    ]
    for worker in workers:
        worker.start()
    results = [queue.get(timeout=30) for _ in workers]
    for worker in workers:
        worker.join(30)
        assert worker.exitcode == 0
    assert results == [("ok", None)] * 4
    assert common.load_json(path)["n"] == 40


def test_file_lock_creates_parent_and_lock_file(tmp_path):
    """锁文件应建在目标同目录，父目录不存在时自动创建。"""
    target = tmp_path / "深层 目录" / "state.json"
    with common.file_lock(target, timeout=2):
        assert target.parent.is_dir()
        assert (tmp_path / "深层 目录" / "state.json.lock").exists()


def test_task_runner_default_cwd_is_data_root_not_gui_data(monkeypatch, tmp_path):
    monkeypatch.setenv("CMCC_DASHBOARD_DATA", str(tmp_path))
    import task_runner
    assert task_runner.TaskRunner()._data_root is paths.dashboard_data_root
