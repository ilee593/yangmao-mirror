"""macOS 打包与平台适配的纯 Python 测试（Windows 上也能跑）。

覆盖：
  · macOS 数据目录（paths / app_desktop 的状态目录）
  · launchd plist 结构与注册文件（不调用真实 launchctl）
  · macOS spec 的扁平布局、架构开关
  · build_macos.sh 的关键步骤（签名 / DMG / 架构校验）
  · requirements 的 darwin 环境标记

真正的 .app 启动、codesign、launchctl 行为无法在 Windows 上验证，见
docs/platform/macos.md 的「未真机验证清单」。
"""
import ast
import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app_desktop
from cmcc_platform import paths
from cmcc_platform.scheduler import LaunchdScheduler, launchd_plist

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "中国移动自动签到"


class MacosDataDirTest(unittest.TestCase):
    def test_paths_defaults_to_application_support(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            legacy = tmp / "code"
            legacy.mkdir()
            env = {k: v for k, v in os.environ.items() if k != "CMCC_DATA_DIR"}
            with mock.patch.object(paths, "code_dir", return_value=legacy), \
                 mock.patch.object(paths.sys, "platform", "darwin"), \
                 mock.patch("pathlib.Path.home", return_value=tmp / "home"), \
                 mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(
                    paths.data_dir(),
                    tmp / "home" / "Library" / "Application Support" / APP_NAME,
                )

    def test_app_desktop_state_dir_is_outside_bundle(self):
        home = Path("/Users/someone")
        with mock.patch.object(app_desktop.sys, "platform", "darwin"), \
             mock.patch.object(app_desktop.sys, "frozen", True, create=True), \
             mock.patch.object(app_desktop, "_base_dir", return_value=Path("/Users/someone/project")), \
             mock.patch("pathlib.Path.home", return_value=home):
            self.assertEqual(
                app_desktop._state_dir(),
                home / "Library" / "Application Support" / APP_NAME / "gui_data",
            )
        # 源码运行不改变原行为
        base = Path("/Users/someone/project")
        with mock.patch.object(app_desktop.sys, "platform", "darwin"), \
             mock.patch.object(app_desktop, "_base_dir", return_value=base):
            self.assertEqual(app_desktop._state_dir(), base / "gui_data")
        base = Path("/opt/app")
        with mock.patch.object(app_desktop.sys, "platform", "win32"), \
             mock.patch.object(app_desktop, "_base_dir", return_value=base):
            self.assertEqual(app_desktop._state_dir(), base / "gui_data")


class LaunchdPlistTest(unittest.TestCase):
    def test_daily_uses_single_calendar_entry(self):
        args = ["/Users/张三/签到 目录/python3", "/Users/张三/签到 目录/run_all.py"]
        data = plistlib.loads(
            launchd_plist("cmcc.morning", args, "/Users/张三/签到 目录", "daily", "1:05")
        )
        self.assertEqual(data["Label"], "cmcc.morning")
        self.assertEqual(data["ProgramArguments"], args)
        self.assertEqual(data["WorkingDirectory"], "/Users/张三/签到 目录")
        self.assertEqual(data["StartCalendarInterval"], {"Hour": 1, "Minute": 5})

    def test_repeating_triggers_expand_to_calendar_list(self):
        for trigger, count in (("hourly", 24), ("90m", 16), ("10m", 144)):
            data = plistlib.loads(
                launchd_plist("cmcc.daily", ["python3"], "/tmp", trigger, "06:00")
            )
            entries = data["StartCalendarInterval"]
            self.assertIsInstance(entries, list)
            self.assertEqual(len(entries), count)
            self.assertEqual(entries[0], {"Hour": 0, "Minute": 0})
            self.assertTrue(all(0 <= e["Hour"] <= 23 and 0 <= e["Minute"] <= 59 for e in entries))

    def test_register_writes_plist_beside_launch_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            base = tmp / "app"
            base.mkdir()
            agents = tmp / "LaunchAgents"
            data_root = tmp / "data"
            scheduler = LaunchdScheduler(
                {"mail": ("MobileMailWatch", "run_mail_watch.bat", "10m", "")},
                base,
                "/usr/bin/python3",
            )
            with mock.patch.object(
                LaunchdScheduler, "directory",
                new_callable=mock.PropertyMock, return_value=agents,
            ), mock.patch("subprocess.run") as run, \
               mock.patch("cmcc_platform.scheduler.data_dir", return_value=data_root), \
               mock.patch("os.getuid", create=True, return_value=501):
                scheduler.register("mail", "00:00")

            data = plistlib.loads((agents / "cmcc.mail.plist").read_bytes())
            self.assertEqual(data["Label"], "cmcc.mail")
            self.assertEqual(data["ProgramArguments"][0], "/usr/bin/python3")
            self.assertIn(str(base / "mail_watch.py"), data["ProgramArguments"])
            self.assertIn(str(data_root / "logs" / "mail_watch.log"), data["ProgramArguments"])
            self.assertEqual(data["WorkingDirectory"], str(data_root))
            self.assertEqual(len(data["StartCalendarInterval"]), 144)
            self.assertTrue((data_root / "logs").is_dir())
            self.assertEqual(
                run.call_args.args[0][:3], ["launchctl", "bootstrap", "gui/501"]
            )


class MacosPackagingFilesTest(unittest.TestCase):
    def _spec_ast(self):
        path = ROOT / "packaging" / "macos" / "签到领福利.spec"
        return path, ast.parse(path.read_text(encoding="utf-8"))

    def test_spec_uses_flat_bundle_and_arch_switch(self):
        path, tree = self._spec_ast()
        text = path.read_text(encoding="utf-8")
        calls = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                calls.setdefault(node.func.id, node)

        exe_kw = {kw.arg: kw.value for kw in calls["EXE"].keywords}
        self.assertEqual(exe_kw["contents_directory"].value, ".",
                         "spec 必须扁平布局，否则 preflight/disk_imports 找不到 .py")
        self.assertIsInstance(exe_kw["target_arch"], ast.Name)

        bundle_kw = {kw.arg: kw.value for kw in calls["BUNDLE"].keywords}
        self.assertEqual(bundle_kw["name"].value, "签到领福利.app")

        self.assertIn("CMCC_MACOS_ARCH", text)
        self.assertIn("'arm64'", text)
        self.assertIn("'x86_64'", text)

    def test_build_script_signs_and_builds_dmg(self):
        script = (ROOT / "packaging" / "macos" / "build_macos.sh").read_text(encoding="utf-8")
        for needle in (
            'codesign --force --deep --sign - "$APP"',
            "codesign --verify --deep --strict",
            "hdiutil create",
            'CMCC_MACOS_ARCH="$ARCH"',
            "lipo -archs",
            '--distpath "$DIST"',
            '--workpath "$WORK"',
        ):
            self.assertIn(needle, script)

    def test_requirements_limit_pywebview_to_macos(self):
        lines = [
            line.strip()
            for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        pywebview = [line for line in lines if line.lower().startswith("pywebview")]
        self.assertTrue(pywebview, "requirements.txt 缺少 pywebview")
        for line in pywebview:
            self.assertIn('sys_platform == "darwin"', line,
                          "pywebview 必须带 darwin 标记，不能影响 Windows/Linux")


class MacosFailDialogTest(unittest.TestCase):
    def test_macos_uses_osascript_without_windows_ctypes(self):
        with mock.patch.object(app_desktop.sys, "platform", "darwin"), \
             mock.patch.object(app_desktop, "_log"), \
             mock.patch("builtins.print"), \
             mock.patch("subprocess.run") as run:
            app_desktop._fail("boom")
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "osascript")
        self.assertEqual(argv[-1], "boom")
        self.assertIn("display alert", " ".join(argv))


if __name__ == "__main__":
    unittest.main()


def test_macos_desktop_state_dir_respects_data_override(tmp_path, monkeypatch):
    import app_desktop
    monkeypatch.setattr(app_desktop.sys, 'platform', 'darwin')
    monkeypatch.setattr(app_desktop.sys, 'frozen', True, raising=False)
    monkeypatch.setenv('CMCC_DATA_DIR', str(tmp_path / 'custom'))
    assert app_desktop._state_dir() == tmp_path / 'custom' / 'gui_data'
