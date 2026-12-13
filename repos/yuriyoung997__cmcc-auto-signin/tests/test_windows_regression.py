# -*- coding: utf-8 -*-
"""Windows 零回退审计（2026-12-05）。

对应 docs/audit/windows-regression.md。全部用 mock / 环境变量模拟，
不真实调用 schtasks、不注册计划任务、不写项目数据。

基线：main（f97060f）。下面 _baseline_* 三个函数是从 `git show main:dashboard.py`
原样拷来的调度器实现，用来断言重构后生成的 PowerShell 与重构前逐字符一致。
"""
import unittest
import json
import subprocess
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _guard  # noqa: F401,E402  隔离真实全局配置（见 tests/_guard.py）

import common  # noqa: E402
import dashboard  # noqa: E402
import features  # noqa: E402
import run_all  # noqa: E402
import run_hidden  # noqa: E402
from cmcc_platform import paths, process, scheduler  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIXED_NOW = datetime(2026, 12, 5, 10, 0, 0)


# ======================================================================
# 基线实现（逐字符拷贝自 main:dashboard.py，勿随重构改动）
# ======================================================================

def _baseline_sched_start(t, now):
    try:
        hh, mm = (int(x) for x in str(t).split(":"))
    except Exception:
        return t
    at = now.replace(hour=hh % 24, minute=mm % 60, second=0, microsecond=0)
    if at <= now:
        at = now + timedelta(minutes=2)
    return at.strftime("%H:%M")


def _baseline_sched_ps(kind, t, pyw, launcher, base, now):
    name, bat, trig, note = dashboard.SCHED_DEF[kind]
    d = str(base)
    if trig == "daily":
        trg = f"$tr=New-ScheduledTaskTrigger -Daily -At '{t}';"
    else:
        start = _baseline_sched_start(t, now)
        iv = {"hourly": "(New-TimeSpan -Hours 1)",
              "90m": "(New-TimeSpan -Minutes 90)",
              "15m": "(New-TimeSpan -Minutes 15)",
              "10m": "(New-TimeSpan -Minutes 10)"}.get(trig, "(New-TimeSpan -Minutes 2)")
        trg = (f"$tr=New-ScheduledTaskTrigger -Once -At '{start}' "
               f"-RepetitionInterval {iv} "
               f"-RepetitionDuration (New-TimeSpan -Days {dashboard.REPEAT_DAYS});")
    ps = (f"$a=New-ScheduledTaskAction -Execute '{pyw}' "
          f"-Argument '\"{launcher}\" \"{d}\\{bat}\"' -WorkingDirectory '{d}';"
          + trg +
          "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
          "-DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew;"
          f"Register-ScheduledTask -TaskName '{name}' -Action $a -Trigger $tr -Settings $s -Force | Out-Null;"
          f"Write-Host '{name} 已注册，" + note.format(t=t) + "'")
    return name, ps


def _baseline_names():
    return ",".join(f"'{n}'" for n in dashboard.SCHED_TASKS)


def _baseline_query_ps():
    names = _baseline_names()
    return ("foreach($n in @(" + names + ")){"
            "$t=Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue;"
            "if($t){$i=Get-ScheduledTaskInfo -TaskName $n;"
            "Write-Host ($n+'  状态='+$t.State+'  下次='+$i.NextRunTime+'  上次结果='+$i.LastTaskResult)}"
            "else{Write-Host ($n+'  未注册')}}")


def _baseline_state_ps():
    names = _baseline_names()
    return ("$o=@();foreach($n in @(" + names + ")){"
            "$t=Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue;"
            "if($t){$i=Get-ScheduledTaskInfo -TaskName $n;"
            "$nx='';if($i.NextRunTime){$nx=$i.NextRunTime.ToString('MM-dd HH:mm')};"
            "$ls='';if($i.LastRunTime){$ls=$i.LastRunTime.ToString('MM-dd HH:mm')};"
            "$o+=[PSCustomObject]@{name=$n;state=[string]$t.State;"
            "at=[string]$t.Triggers[0].StartBoundary;"
            "next=$nx;last=$ls;"
            "code=[int]$i.LastTaskResult}}};"
            "ConvertTo-Json @($o) -Compress")


def _baseline_unreg_all_ps():
    names = ",".join(f"'{v[0]}'" for v in dashboard.SCHED_DEF.values())
    return (f"foreach($n in @({names})){{"
            "Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue};"
            "Write-Host '全部计划任务已注销'")


class _FixedDatetime:
    @staticmethod
    def now():
        return FIXED_NOW


@pytest.fixture
def fixed_clock(monkeypatch):
    monkeypatch.setattr(scheduler, "datetime", _FixedDatetime)


# ======================================================================
# 1) WindowsScheduler：schtasks / PowerShell 命令与改动前逐字符一致
# ======================================================================

@pytest.mark.parametrize("kind,time", [
    ("morning", "11:40"),
    ("daily", "06:00"),
    ("mail", "00:00"),
    ("keepalive", "00:00"),
])
def test_register_script_matches_main_baseline(fixed_clock, tmp_path, kind, time):
    base = tmp_path / "项目 目录"
    pyw = r"C:\Program Files\Python311\pythonw.exe"
    launcher = str(base / "run_hidden.py")
    got = scheduler.WindowsScheduler(
        dashboard.SCHED_DEF, base, pyw).register_script(kind, time, launcher, scheduler.sched_start)
    want = _baseline_sched_ps(kind, time, pyw, launcher, base, FIXED_NOW)
    assert got == want


def test_query_and_state_scripts_match_main_baseline():
    sched = scheduler.WindowsScheduler(dashboard.SCHED_DEF, ROOT, "pythonw.exe")
    assert sched.query_script() == _baseline_query_ps()
    assert sched.state_script() == _baseline_state_ps()


def test_unregister_scripts_match_main_baseline():
    sched = scheduler.WindowsScheduler(dashboard.SCHED_DEF, ROOT, "pythonw.exe")
    assert sched.unregister_all_script() == _baseline_unreg_all_ps()
    name = dashboard.SCHED_DEF["mail"][0]
    assert sched.unregister_script("mail") == (
        f"Unregister-ScheduledTask -TaskName '{name}' -Confirm:$false; Write-Host '{name} 已注销'")


def test_powershell_command_construction_matches_main():
    script = "Write-Host 'ok'"
    assert scheduler.WindowsScheduler.command(script) == [
        "powershell", "-NoProfile", "-Command", script]
    assert scheduler.WindowsScheduler.command(script, False) == [
        "powershell", "-NoProfile", "-NonInteractive", "-Command", script]


def test_dashboard_effective_commands_match_baseline(monkeypatch, fixed_clock):
    """dashboard 的四个计划任务入口在 Windows 上仍走同一组 PowerShell 命令。"""
    monkeypatch.setattr(dashboard, "IS_WIN", True)
    monkeypatch.setattr(dashboard, "_pythonw", lambda: r"C:\py\pythonw.exe")
    monkeypatch.setattr(dashboard, "_start",
                        lambda label, cmd, **kw: {"ok": True, "cmd": cmd})
    base = dashboard.BASE
    launcher = str(base / "run_hidden.py")

    query = dashboard._act_sched_query({}, [])
    assert query["cmd"] == ["powershell", "-NoProfile", "-Command", _baseline_query_ps()]

    reg = dashboard._act_sched_reg({"kind": "daily", "time": "06:00"}, [])
    _name, want = _baseline_sched_ps(
        "daily", "06:00", r"C:\py\pythonw.exe", launcher, base, FIXED_NOW)
    assert reg["cmd"] == ["powershell", "-NoProfile", "-Command", want]

    unreg = dashboard._act_sched_unreg({"name": "MobileMailWatch"}, [])
    assert unreg["cmd"] == [
        "powershell", "-NoProfile", "-Command",
        "Unregister-ScheduledTask -TaskName 'MobileMailWatch' -Confirm:$false; "
        "Write-Host 'MobileMailWatch 已注销'"]

    unreg_all = dashboard._act_sched_unreg_all({}, [])
    assert unreg_all["cmd"] == [
        "powershell", "-NoProfile", "-Command", _baseline_unreg_all_ps()]


def test_scheduler_state_read_uses_noninteractive_powershell(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return types.SimpleNamespace(stdout=b"[]", returncode=0)

    with dashboard._SCHED_LOCK:
        dashboard._SCHED_CACHE.update(at=0.0, data=[], ok=None, th=None)
    monkeypatch.setattr(dashboard, "IS_WIN", True)
    monkeypatch.setattr(dashboard.subprocess, "run", fake_run)
    dashboard._sched_read_sync()
    assert seen["cmd"][:4] == ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
    assert seen["cmd"][4] == _baseline_state_ps()


# ======================================================================
# 2) 数据目录：Windows 仍指向 exe/源码目录，旧目录原地可读
# ======================================================================

def test_windows_source_data_dir_is_project_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.setattr(paths, "code_dir", lambda: tmp_path)
    monkeypatch.setattr(paths.sys, "platform", "win32")
    assert paths.data_dir() == tmp_path
    # 旧目录不存在也返回源码目录，不会迁移/新建别处
    assert not (tmp_path / "gui_data").exists()
    assert paths.data_dir() == tmp_path


def test_windows_frozen_data_dir_is_exe_dir_and_legacy_files_readable(monkeypatch, tmp_path):
    exe_dir = tmp_path / "dist"
    (exe_dir / "gui_data").mkdir(parents=True)
    (exe_dir / "configs").mkdir()
    (exe_dir / "logs").mkdir()
    cfg = {"phone": "13800001234", "app_token": "token"}
    (exe_dir / "configs" / "demo.json").write_text(
        json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    stats = {"qwhdhub:13800001234": {"sign_days": 3}}
    (exe_dir / "gui_data" / "stats.json").write_text(
        json.dumps(stats, ensure_ascii=False), encoding="utf-8")

    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(paths.sys, "executable", str(exe_dir / "签到领福利.exe"))
    monkeypatch.setattr(paths.sys, "platform", "win32")

    assert paths.code_dir() == exe_dir
    assert paths.data_dir() == exe_dir
    assert common.load_json(exe_dir / "configs" / "demo.json") == cfg
    assert common.load_json(exe_dir / "gui_data" / "stats.json") == stats
    # 仍是原地读取，不产生新的数据根
    assert sorted(p.name for p in exe_dir.iterdir()) == ["configs", "gui_data", "logs"]


def test_windows_data_dir_override_still_opt_in(monkeypatch, tmp_path):
    exe_dir = tmp_path / "dist"
    exe_dir.mkdir()
    override = tmp_path / "数据 覆盖"
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(paths.sys, "executable", str(exe_dir / "签到领福利.exe"))
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setenv("CMCC_DATA_DIR", str(override))
    assert paths.data_dir() == override.resolve()


def test_dashboard_data_root_defaults_to_project_on_windows(monkeypatch):
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert dashboard._data_root() == dashboard.BASE
    monkeypatch.delenv("CMCC_DASHBOARD_DATA", raising=False)
    assert dashboard._data_dir() == dashboard.BASE / "gui_data"


# ======================================================================
# 3) msvcrt 文件锁与无窗口子进程行为保持
# ======================================================================

def test_msvcrt_lock_path_still_used_on_windows(monkeypatch, tmp_path):
    from cmcc_platform import filelock

    calls = []
    fake = types.SimpleNamespace(
        LK_NBLCK=1, LK_UNLCK=2,
        locking=lambda fd, mode, nbytes: calls.append(mode))
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(filelock, "os", types.SimpleNamespace(name="nt", SEEK_END=filelock.os.SEEK_END))

    lock = tmp_path / "state.json"
    with common.file_lock(lock, timeout=1):
        pass
    assert calls == [fake.LK_NBLCK, fake.LK_UNLCK]
    assert (tmp_path / "state.json.lock").read_bytes() == b"0"


def test_lock_timeout_uses_monotonic(monkeypatch, tmp_path):
    from cmcc_platform import filelock

    def locked(fd, mode, nbytes):
        raise OSError("locked")

    fake = types.SimpleNamespace(LK_NBLCK=1, LK_UNLCK=2, locking=locked)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(filelock, "os", types.SimpleNamespace(name="nt", SEEK_END=filelock.os.SEEK_END))
    ticks = iter([0.0, 99.0])
    monkeypatch.setattr(filelock.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(filelock.time, "sleep",
                        lambda s: pytest.fail("超时前不应 sleep"))
    with pytest.raises(TimeoutError):
        with common.file_lock(tmp_path / "x.json", timeout=1):
            pass


def test_no_window_flags_unchanged():
    assert process.WINDOWS_NO_WINDOW == 0x08000000
    assert run_hidden.CREATE_NO_WINDOW == process.WINDOWS_NO_WINDOW
    assert dashboard.NO_WINDOW is process.NO_WINDOW
    import mail_watch
    assert mail_watch.NO_WINDOW is process.NO_WINDOW
    if sys.platform == "win32":
        assert process.NO_WINDOW == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        assert process.NO_WINDOW == 0


def test_terminate_windows_uses_taskkill_tree(monkeypatch):
    calls = []
    monkeypatch.setattr(process.subprocess, "run",
                        lambda cmd, **kw: calls.append((cmd, kw)))
    proc = types.SimpleNamespace(pid=4242)
    process.terminate(proc, windows=True)
    assert calls[0][0] == ["taskkill", "/PID", "4242", "/T", "/F"]
    assert calls[0][1]["creationflags"] == process.NO_WINDOW


# ======================================================================
# 4) dashboard 默认仅监听 127.0.0.1，本机请求无需 token
# ======================================================================

def _clean_token_env(monkeypatch):
    for name in ("CMCC_DASH_TOKEN", "CMCC_DASH_TOKEN_FILE",
                 "CMCC_DASH_TRUSTED_AUTHORITIES"):
        monkeypatch.delenv(name, raising=False)


def test_dashboard_defaults_to_loopback_without_token(monkeypatch):
    _clean_token_env(monkeypatch)
    assert dashboard.DEFAULT_HOST == "127.0.0.1"
    cfg = dashboard.build_server_config()
    assert (cfg.host, cfg.remote, cfg.token, cfg.authorities) == (
        "127.0.0.1", False, "", frozenset())
    assert dashboard.LOCAL_AUTH == dashboard.ServerAuth(False, "", frozenset())


def test_local_request_needs_no_authorization(monkeypatch):
    _clean_token_env(monkeypatch)
    handler = dashboard.Handler.__new__(dashboard.Handler)
    handler.headers = {"Host": "127.0.0.1:8765"}
    handler.server = types.SimpleNamespace(auth=dashboard.LOCAL_AUTH)
    assert handler._authorized() is True

    handler.headers = {"Host": "evil.example:8765"}
    assert handler._authorized() is False


def test_remote_binding_requires_token(monkeypatch):
    _clean_token_env(monkeypatch)
    with pytest.raises(ValueError):
        dashboard.build_server_config("0.0.0.0")
    cfg = dashboard.build_server_config("0.0.0.0", token="s3cret")
    assert cfg.remote is True and cfg.token == "s3cret"
    assert "0.0.0.0:8765" in cfg.authorities


# ======================================================================
# 5) WIP 门控不触碰周三充值日 / 晨间一站式
# ======================================================================

def test_wednesday_recharge_is_not_wip_gated(monkeypatch):
    """2026-12-09 转正：周三充值日签到已实测通过（4167 打卡成功 → 今日已签）。

    仍然没有独立平台入口（活动跟着签到页的票走，由晨间任务统一带 --wed），
    但门控必须放开：不设 CMCC_ENABLE_WIP 也能跑。
    """
    monkeypatch.delenv("CMCC_ENABLE_WIP", raising=False)
    assert features.is_wip("wed") is False
    assert features.blocked("wed") is False
    assert "wed" not in run_all.PLATFORMS

    # 晨间计划任务的参数仍然带 --wed
    args = scheduler.task_arguments("morning", "python", str(ROOT), str(ROOT))
    assert "--wed" in args
    assert "--seckill" in args


def test_keepalive_task_arguments_use_run_all_app_keepalive():
    """macOS / Linux / Docker / 冻结版都从同一份参数表取命令。"""
    args = scheduler.task_arguments("keepalive", "python", str(ROOT), str(ROOT))
    assert "--app-keepalive" in args
    assert args[args.index("--log") + 1].endswith("app_keepalive.log")


def test_wednesday_only_dispatches_run_wed(monkeypatch):
    monkeypatch.delenv("CMCC_ENABLE_WIP", raising=False)
    called = []
    monkeypatch.setattr(run_all, "run_wed",
                        lambda dry: called.append(dry) or [("wed", "测试号", True, 0)])
    monkeypatch.setattr(run_all, "load_policy", lambda: {})
    monkeypatch.setattr(sys, "argv", ["run_all.py", "--wed-only", "--dry-run"])
    rc = run_all.main()
    assert called == [True]
    assert rc == 0


def test_default_platforms_are_not_wip_blocked(monkeypatch):
    monkeypatch.delenv("CMCC_ENABLE_WIP", raising=False)
    # run_all 默认 keys = qwhd, bass
    for key in ("qwhd", "bass", "doumi"):
        assert features.blocked(key) is False


# ======================================================================
# 6) 配置 / 统计读写格式未变
# ======================================================================

def test_config_and_stats_json_format_unchanged(tmp_path):
    obj = {"phone": "13800001234", "sign_days": 3, "备注": "中文"}
    path = tmp_path / "stats.json"
    common.atomic_write_json(path, obj, indent=1)
    assert path.read_text(encoding="utf-8") == json.dumps(obj, ensure_ascii=False, indent=1)
    assert common.load_json(path) == obj
    assert common.stats_key("qwhdhub", "13800001234") == "qwhdhub:13800001234"
    assert common.stats_key("qwhdhub", "qwhdhub:13800001234") == "qwhdhub:13800001234"


def test_stats_fields_unchanged():
    assert common.PLAT_STATS_FIELDS == {
        "qwhdhub": frozenset({"sign_days", "today_signed_qwhd",
                              "token_qwhd", "token_qwhd_at"}),
        "BASS": frozenset({"fodder", "stage", "fb_exchange",
                           "today_signed_bass", "token_bass", "token_bass_at"}),
    }


# ======================================================================
# 7) 打包路径：spec / exe 命名 / sys.frozen 路径未被改坏
# ======================================================================

def test_windows_spec_still_builds_same_exe():
    spec = (ROOT / "签到领福利.spec").read_text(encoding="utf-8")
    assert "name='签到领福利'" in spec
    assert "console=False" in spec
    assert "['app_desktop.py']" in spec
    build = (ROOT / "build_exe.bat").read_text(encoding="utf-8")
    assert "签到领福利.spec" in build


def test_frozen_script_path_prefers_exe_dir_then_bundle(monkeypatch, tmp_path):
    exe_dir = tmp_path / "dist"
    exe_dir.mkdir()
    bundle = tmp_path / "_MEI123"
    bundle.mkdir()
    (exe_dir / "run_all.py").write_text("", encoding="utf-8")
    (bundle / "cmcc_fj.py").write_text("", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "签到领福利.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.delenv("CMCC_DATA_DIR", raising=False)

    assert common.script_path("run_all.py") == exe_dir / "run_all.py"
    assert common.script_path("cmcc_fj.py") == bundle / "cmcc_fj.py"


def test_desktop_state_dir_windows_unchanged(monkeypatch, tmp_path):
    import app_desktop
    exe = tmp_path / "签到领福利.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "platform", "win32")
    assert app_desktop._state_dir() == tmp_path / "gui_data"


class DiskImportsPackageTests(unittest.TestCase):
    """D04 M1：冻结版也要能从磁盘热加载 cmcc_platform 包。"""

    def test_finder_serves_platform_package_from_disk(self):
        import disk_imports
        from pathlib import Path
        base = Path(disk_imports.__file__).resolve().parent
        finder = disk_imports._DiskProjectFinder(base)
        self.assertEqual(finder.pkg, "cmcc_platform")
        spec = finder.find_spec("cmcc_platform")
        self.assertIsNotNone(spec)
        sub = finder.find_spec("cmcc_platform.paths", spec.submodule_search_locations)
        self.assertIsNotNone(sub)
        self.assertTrue(str(sub.origin).startswith(str(base)))
        self.assertIsNone(finder.find_spec("os.path"))

    def test_finder_serves_filelock_and_stats_store_from_disk(self):
        import disk_imports

        base = Path(disk_imports.__file__).resolve().parent
        finder = disk_imports._DiskProjectFinder(base)
        package = finder.find_spec("cmcc_platform")
        lock = finder.find_spec("cmcc_platform.filelock", package.submodule_search_locations)
        self.assertEqual(Path(lock.origin), base / "cmcc_platform" / "filelock.py")
        stats = finder.find_spec("stats_store")
        self.assertEqual(Path(stats.origin), base / "stats_store.py")
