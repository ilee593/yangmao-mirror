# -*- coding: utf-8 -*-
"""签到控制台 · 桌面版入口
pywebview 原生窗口 + 内置本地服务，双击即用，无浏览器痕迹。
运行:  python app_desktop.py     （需 pip install pywebview）
打包:  见 build_exe.bat

窗口起不来时（缺 WebView2 运行时等）自动回退到默认浏览器，服务保持常驻，
不再出现"双击闪一下就没"的情况；异常会写进 gui_data/startup.log
（macOS 打包版写进 ~/Library/Application Support/中国移动自动签到/gui_data/startup.log）。
"""
import os
import sys
import time
import traceback
from pathlib import Path

# macOS 的 .app 从 DMG/下载目录首次启动时会被 Gatekeeper 移进随机只读路径
# （App Translocation），写包内 gui_data 会直接失败。状态与日志统一放用户数据目录。
APP_DATA_NAME = "中国移动自动签到"


def _base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _state_dir():
    """运行时状态目录：Windows/源码运行保持 gui_data，macOS 打包版放 Application Support。

    只对 frozen 生效，源码运行（python app_desktop.py）的目录行为完全不变。
    macOS 下与 common.data_dir() 的约定对齐：数据根目录 + gui_data，
    这样 dashboard 的 stats/runs 与任务脚本写的 gui_data 是同一份。
    """
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        from cmcc_platform.paths import data_dir
        return data_dir() / "gui_data"
    return _base_dir() / "gui_data"


def _log(msg):
    try:
        d = _state_dir()
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "startup.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception as exc:
        from common import _swallow
        _swallow("desktop.startup_log", exc)


def _fail(msg):
    """无窗口环境下的错误提示（Windows 弹原生对话框，macOS 用 osascript，否则打印）"""
    _log("FAIL: " + msg)
    print(msg)
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "签到控制台", 0x10)
        elif sys.platform == "darwin":
            # 参数走 argv 而不是拼进 AppleScript，避免把消息内容当脚本执行
            import subprocess
            subprocess.run(
                ["osascript",
                 "-e", "on run argv",
                 "-e", "display alert \"签到控制台\" message (item 1 of argv)",
                 "-e", "end run", msg],
                capture_output=True, timeout=120,
            )
    except Exception as exc:
        from common import _swallow
        _swallow("desktop.messagebox", exc)


RUN_SCRIPT_FLAG = "--run-script"


def _disk_first():
    """让项目里的 .py 从磁盘加载（打包后 exe 内的副本会过期）。

    见 disk_imports.py 的说明：以前是每个模块单独打补丁，漏一次就是
    「界面文字是新的、数字是旧的」。这里统一成一处。

    这个引导文件自己也从磁盘读：它一旦被冻进 exe，以后想改查找规则
    又得重建一次，等于把同一个坑留在了修坑的工具上。
    """
    base = _base_dir()
    mod = None
    src = Path(base) / "disk_imports.py"
    if getattr(sys, "frozen", False) and src.is_file():
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("_disk_imports", str(src))
            mod = importlib.util.module_from_spec(spec)
            sys.modules["_disk_imports"] = mod
            spec.loader.exec_module(mod)
        except Exception:
            _log("disk_imports 从磁盘加载失败：" + traceback.format_exc())
            mod = None
    if mod is None:
        try:
            import disk_imports as mod      # 冻结副本兜底
        except Exception:
            return None
    try:
        return mod.install(base)
    except Exception:
        _log("disk_imports 安装失败：" + traceback.format_exc())
        return None


def dispatch_run_script() -> bool:
    """把自己当解释器用：`签到领福利.exe --run-script cmcc_sign.py --config x`。

    打包后的 exe 里带着 Python 运行时，任务脚本由它自己跑，
    这样用户机器上**不需要装 Python**。命中就执行脚本并返回 True。
    """
    if len(sys.argv) < 3 or sys.argv[1] != RUN_SCRIPT_FLAG:
        return False
    import runpy

    # 任务脚本在磁盘上，它 import 的 common / dashboard 也必须取磁盘那份，
    # 否则改完规则重建 exe 之前，跑的还是打包当天的逻辑。
    _disk_first()

    target = Path(sys.argv[2])
    if not target.is_file():
        print(f"找不到脚本：{target}", file=sys.stderr)
        raise SystemExit(1)
    # 脚本自己会读 sys.argv（argparse），所以要把前面的 exe/--run-script 摘掉
    sys.argv = [str(target)] + sys.argv[3:]
    runpy.run_path(str(target), run_name="__main__")
    return True


def main():
    _log("启动")
    # dashboard 在 import 阶段就会 mkdir(gui_data)。macOS 包内的 gui_data 在
    # translocation 下不可写，启动即崩；用 dashboard 已支持的覆盖变量指到用户目录。
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        os.environ.setdefault("CMCC_DASHBOARD_DATA", str(_state_dir()))
    _disk_first()                        # 必须在 import dashboard 之前
    try:
        import dashboard  # 同目录的 Web 控制台模块
    except Exception as e:
        _fail(f"找不到 dashboard.py，请把本程序放在项目根目录（与 cmcc_sign.py 同级）。\n\n{e}")
        return

    # 冻结态下任务脚本由 exe 自带运行时以 --run-script 执行，preflight 只确认脚本在同目录；
    # 缺失时启动前就弹窗说明，不让用户点了签到才报错。
    ok, msg = dashboard.preflight(force=True)
    if not ok:
        _fail(msg)

    srv, err = dashboard.make_server()
    if srv is None:
        _fail(err)
        return

    import threading
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    _log(f"服务已监听 {url}")

    try:
        import webview
    except ImportError:
        webview = None

    if webview is not None:
        try:
            icon = os.path.join(str(_base_dir()), "app.ico")
            webview.create_window(
                "签到控制台", url, width=1440, height=920,
                min_size=(1000, 680), background_color="#0b0d12",
            )
            t0 = time.time()
            try:
                webview.start(icon=icon if os.path.exists(icon) else None)
            except TypeError:
                webview.start()
            spent = time.time() - t0
            _log(f"webview.start 返回，耗时 {spent:.1f}s")
            # 正常使用下 start() 会一直阻塞到窗口关闭；几秒内就返回说明窗口没起来
            if spent > 3:
                _log("窗口正常关闭，退出")
                os._exit(0)
            _log("窗口疑似未创建，回退浏览器模式")
        except Exception as e:
            _log("webview 异常：" + traceback.format_exc())
            print(f"webview 启动失败：{e}")

    # 回退：默认浏览器打开，服务常驻
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception as exc:
        from common import _swallow
        _swallow("desktop.browser", exc)
    _log(f"回退浏览器模式，服务常驻 {url}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    try:
        if dispatch_run_script():
            raise SystemExit(0)
        main()
    except SystemExit:
        raise
    except Exception:
        _fail("未捕获异常：\n" + traceback.format_exc())
