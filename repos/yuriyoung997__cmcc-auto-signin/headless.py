#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""headless.py —— 控制台的无头（无 pywebview / 无显示器）入口。

用途：在 Linux 服务器、Docker 容器、SSH 会话里把同一个 Web 控制台跑起来，
不弹窗口、不自动开浏览器。默认只监听 127.0.0.1；需要远程访问时按
dashboard.py 的认证模型传 `--host` 并配置 token（见 docs/platform/linux.md）。

    python headless.py --port 8765
    python headless.py --port 8765 --open-browser     # 本机桌面环境下顺手开浏览器
    CMCC_DASH_TOKEN=... python headless.py --host 0.0.0.0 --port 8765

与 dashboard.py 的关系：本文件只做「参数解析 + 绑定端口 + 常驻」，
监听配置与每请求鉴权全部复用 dashboard（build_server_config / Handler），
所以界面、接口、鉴权只有一份实现，不存在无头版和桌面版行为分叉。

数据目录：默认沿用 cmcc_platform.paths.data_dir()，并把控制台的
gui_data 一并指到该目录下（此前控制台写死在程序目录，装到 /opt
或 /usr/local 后不可写）。显式设置 CMCC_DASHBOARD_DATA 仍然优先。
"""

import argparse
import os
import signal
import sys
import threading
from pathlib import Path


def default_port() -> int:
    try:
        return int(os.environ.get("CMCC_DASH_PORT", "8765"))
    except ValueError:
        return 8765


def configure_data_dir(override: str = "") -> Path:
    """把控制台状态落到持久化目录，返回实际使用的 gui_data 路径。

    必须在 import dashboard 之前调用：dashboard 在 import 阶段就会
    mkdir gui_data 并创建日志文件。
    """
    if override:
        os.environ["CMCC_DATA_DIR"] = str(Path(override).expanduser().resolve())
    from cmcc_platform.paths import data_dir
    target = Path(os.environ.get("CMCC_DASHBOARD_DATA") or data_dir() / "gui_data")
    os.environ.setdefault("CMCC_DASHBOARD_DATA", str(target))
    target.mkdir(parents=True, exist_ok=True)
    return target


def load_config(host: str, port: int, token=None, authorities=None):
    """按 dashboard 的规则校验监听配置（非回环必须带 token）。

    token 只从环境变量 / 文件读取（CMCC_DASH_TOKEN、CMCC_DASH_TOKEN_FILE），
    不提供命令行参数，避免出现在 ps 与 shell 历史里。
    """
    import dashboard
    if authorities is None:
        raw = os.environ.get(dashboard.AUTHORITY_ENV, "")
        authorities = [x.strip() for x in raw.split(",") if x.strip()]
    return dashboard.build_server_config(host, port, token, authorities or None)


def build_server(config):
    """创建（未启动的）控制台 HTTP 服务。端口占用直接报错，不顺延。"""
    import dashboard
    server = dashboard.ConsoleServer((config.host, config.port), dashboard.Handler)
    server.auth = dashboard.ServerAuth(config.remote, config.token, config.authorities)
    return server


def _install_stop_handlers(stop: threading.Event) -> dict:
    """注册停止信号，返回原处理器以便退出时还原（别污染宿主进程）。"""
    previous = {}

    def _stop(_signum, _frame):
        stop.set()

    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                previous[sig] = signal.signal(sig, _stop)
            except (ValueError, OSError) as exc:
                # 非主线程 / 平台不支持：保留默认处理器，记录原因便于排查
                from common import _swallow
                _swallow("headless.signal", exc)
    return previous


def _restore_handlers(previous: dict) -> None:
    for sig, handler in previous.items():
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError) as exc:
            from common import _swallow
            _swallow("headless.signal_restore", exc)


def serve(server, stop: threading.Event) -> None:
    """在工作线程里 serve_forever，主线程等停止信号后优雅关闭。

    不在信号处理函数里直接调 serve_forever 的 shutdown()：那会
    等待同一线程里的循环退出，形成死锁。
    """
    worker = threading.Thread(target=server.serve_forever, name="cmcc-console", daemon=True)
    worker.start()
    previous = _install_stop_handlers(stop)
    try:
        while not stop.wait(0.5):
            pass
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
        _restore_handlers(previous)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="headless.py",
        description="中国移动自动签到 · 无头 Web 控制台（不依赖 pywebview / 显示器）",
    )
    parser.add_argument("--port", type=int, default=None,
                        help="监听端口（默认取 CMCC_DASH_PORT，未设置则 8765；0 表示随机端口）")
    parser.add_argument("--host", default=os.environ.get("CMCC_DASH_HOST", "127.0.0.1"),
                        help="监听地址（默认 127.0.0.1；非回环必须配置 CMCC_DASH_TOKEN 或 "
                             "CMCC_DASH_TOKEN_FILE，否则拒绝启动）")
    parser.add_argument("--trusted-authority", dest="authorities", action="append",
                        metavar="HOST[:PORT]",
                        help="远程模式的 Host/Origin 白名单，可重复；也可用 "
                             "CMCC_DASH_TRUSTED_AUTHORITIES（逗号分隔）")
    parser.add_argument("--data-dir", default="",
                        help="数据目录（等价于设置 CMCC_DATA_DIR，默认按 XDG 规则）")
    parser.add_argument("--open-browser", action="store_true",
                        help="启动后调用默认浏览器打开控制台（桌面环境用）")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    port = default_port() if args.port is None else args.port
    if not 0 <= port <= 65535:
        print(f"端口不合法：{port}", file=sys.stderr)
        return 2
    data = configure_data_dir(args.data_dir)

    # 冻结版（PyInstaller onedir）里按钮执行脚本走 `exe --run-script x.py`，
    # 复用桌面入口的实现，保证两条入口的参数约定一致。
    if getattr(sys, "frozen", False):
        import app_desktop
        app_desktop._disk_first()

    import dashboard

    try:
        config = load_config(args.host, port, None, args.authorities)
    except ValueError as exc:
        print(f"拒绝启动：{exc}", file=sys.stderr)
        return 2

    ok, msg = dashboard.preflight(force=True)
    if not ok:
        print(f"警告：{msg}", file=sys.stderr)

    try:
        server = build_server(config)
    except OSError as exc:
        print(f"无法监听 {config.host}:{config.port}：{exc}\n"
              "端口可能已被占用，请用 --port 换一个。", file=sys.stderr)
        return 1

    url = f"http://{config.host}:{server.server_address[1]}"
    print(f"签到控制台已启动（无头模式）：{url}")
    print(f"数据目录：{data}")
    if config.remote:
        print("远程模式：请求必须携带 Authorization: Bearer <token>，"
              "Host/Origin 需命中 --trusted-authority 白名单。")
    print("按 Ctrl+C 或发送 SIGTERM 退出。", flush=True)

    if args.open_browser:
        import webbrowser
        try:
            webbrowser.open(url)
        except Exception as exc:
            from common import _swallow
            _swallow("headless.browser", exc)

    serve(server, threading.Event())
    print("已退出")
    return 0


if __name__ == "__main__":
    # 冻结版的子进程入口：`cmcc-console --run-script run_all.py --xxx`
    if len(sys.argv) >= 2 and sys.argv[1] == "--run-script":
        from app_desktop import dispatch_run_script
        dispatch_run_script()
        sys.exit(0)
    sys.exit(main())
