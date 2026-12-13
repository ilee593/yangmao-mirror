"""In-container scheduler.

The desktop app registers OS tasks (Windows Task Scheduler, launchd, systemd).
A slim Docker image has none of those, so this module runs a small built-in
loop instead. Task kinds and trigger types come from ``dashboard.SCHED_DEF``;
only the wall-clock anchor differs (``dashboard.SCHED_PLAN`` by default).

Importing this module never starts a scheduler, spawns a process or sends a
request -- ``main`` is the only entry point that does, which keeps unit tests
purely computational.
"""
import argparse
import os
import signal
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

from .paths import code_dir, data_dir
from .scheduler import task_arguments

# Mirrors dashboard.SCHED_PLAN; tests assert the two stay in sync.
DEFAULT_PLAN = {"morning": "11:40", "daily": "06:00", "mail": "00:00", "keepalive": "00:00"}
INTERVALS = {"hourly": 60, "90m": 90, "15m": 15, "10m": 10, "2m": 2}
# 启动失败后的重试间隔：不在每个 tick 里狂刷，也不至于把每日任务整天错过。
LAUNCH_RETRY = timedelta(minutes=5)


def _log(message):
    """运行日志走 stderr，由 ``docker logs`` 收集（模块既有的输出方式）。"""
    print(f"[docker_runner] {message}", file=sys.stderr, flush=True)


def _minutes(value):
    hour, minute = (int(x) for x in str(value).split(":"))
    return hour * 60 + minute


def next_run(trigger, anchor, now):
    """Return the next datetime after ``now`` for a SCHED_DEF trigger."""
    if trigger == "daily":
        at = now.replace(hour=_minutes(anchor) // 60,
                         minute=_minutes(anchor) % 60,
                         second=0, microsecond=0)
        return at if at > now else at + timedelta(days=1)
    interval = INTERVALS[trigger]
    offset = _minutes(anchor) % interval
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    minute = midnight + timedelta(minutes=offset)
    while minute <= now:
        minute += timedelta(minutes=interval)
    return minute


def build_arguments(kind, python, base, log_dir):
    """Task argv from the shared catalogue, with logs moved to persistent data."""
    args = task_arguments(kind, python, base)
    logs = str(Path(base) / "logs")
    return [str(Path(log_dir) / Path(a).name) if str(a).startswith(logs) else a
            for a in args]


class DockerRunner:
    """Track the next due time per task kind and invoke ``launch`` when due.

    ``children`` holds ``(kind, proc)`` for every spawned-but-not-yet-reaped
    process; ``status`` records the last launch/exit per kind so callers can
    tell whether the previous run succeeded.
    """

    def __init__(self, definitions, plan=None, launch=None, *,
                 now=datetime.now, python=None, base=None, log_dir=None):
        plan = dict(DEFAULT_PLAN) if plan is None else dict(plan)
        self.definitions = definitions
        self.plan = {kind: plan.get(kind, DEFAULT_PLAN.get(kind, "00:00"))
                     for kind in definitions}
        self.launch = launch or self._spawn
        self.now = now
        self.python = python or sys.executable
        self.base = Path(base) if base else code_dir()
        self.log_dir = Path(log_dir) if log_dir else data_dir() / "logs"
        self.children = []
        self.status = {kind: {"started": None, "finished": None,
                              "exit_code": None, "error": None, "runs": 0}
                       for kind in definitions}
        # 启动瞬间正好落在计划时刻时也应立即执行一次，所以回退 1 微秒取「今天这一档」。
        start = self.now() - timedelta(microseconds=1)
        self._next = {kind: next_run(definition[2], self.plan[kind], start)
                      for kind, definition in definitions.items()}

    @property
    def next_at(self):
        return dict(self._next)

    def due(self, now=None):
        now = now or self.now()
        return [kind for kind, at in self._next.items() if at <= now]

    def tick(self, now=None):
        now = now or self.now()
        self._reap(now)
        fired = []
        for kind in self.due(now):
            trigger = self.definitions[kind][2]
            # 先算好下一档；跳过推到下一档，启动失败则隔 LAUNCH_RETRY 重试（不晚于下一档）。
            nxt = next_run(trigger, self.plan[kind], now)
            if self._is_running(kind):
                _log(f"{kind} 上一次运行尚未结束，跳过本次到期")
                self._next[kind] = nxt
                continue
            try:
                args = build_arguments(kind, self.python, self.base, self.log_dir)
                proc = self.launch(kind, args)
            except Exception as e:          # 单个任务启动失败不能拖垮整轮
                self.status[kind]["error"] = f"{type(e).__name__}: {e}"
                retry = min(nxt, now + LAUNCH_RETRY)
                _log(f"{kind} 启动失败：{type(e).__name__}: {e}；{retry:%H:%M} 重试")
                self._next[kind] = retry
                continue
            if proc is not None and hasattr(proc, "poll"):
                self.children.append((kind, proc))
            self.status[kind].update(started=now, finished=None, exit_code=None,
                                     error=None, runs=self.status[kind]["runs"] + 1)
            self._next[kind] = nxt
            fired.append(kind)
        return fired

    def run(self, stop=None, interval=30):
        stop = stop or threading.Event()
        while not stop.is_set():
            self.tick()
            stop.wait(interval)
        return self._stop_children()

    def _spawn(self, kind, args):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        return subprocess.Popen(
            args, cwd=str(self.base), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt")

    def _is_running(self, kind):
        """同一任务上一次还在跑时不再叠加启动。

        只看 ``_reap`` 之后留下的 ``children``，不再二次 poll：否则子进程恰好在
        reap 与这里之间退出时，会启动新一轮却漏记上一轮的退出码。"""
        return any(k == kind for k, _ in self.children)

    def _reap(self, now=None):
        """回收已退出的子进程，把退出码与结束时间写入 ``status``。"""
        now = now or self.now()
        alive = []
        for kind, proc in self.children:
            code = proc.poll()
            if code is None:
                alive.append((kind, proc))
                continue
            self.status[kind]["exit_code"] = code
            self.status[kind]["finished"] = now
            if code:
                _log(f"{kind} 退出码 {code}")
        self.children = alive

    def _stop_children(self):
        for kind, proc in self.children:
            self._signal(proc, "terminate")
            code = None
            try:
                code = proc.wait(timeout=5)
            except Exception:
                self._signal(proc, "kill")
                try:
                    code = proc.wait(timeout=5)
                except Exception:
                    pass
            if code is not None:
                self.status[kind]["exit_code"] = code
                self.status[kind]["finished"] = self.now()
        self.children.clear()

    @staticmethod
    def _signal(proc, name):
        """向整个进程组发信号（子进程在独立会话中），失败则退回直接子进程。"""
        if os.name != "nt":
            try:
                import signal
                sig = signal.SIGTERM if name == "terminate" else signal.SIGKILL
                os.killpg(os.getpgid(proc.pid), sig)
                return
            except Exception:
                pass
        try:
            getattr(proc, name)()
        except Exception:
            pass


def _plan_value(text):
    kind, _, value = text.partition("=")
    if not kind or not value:
        raise argparse.ArgumentTypeError("应为 kind=HH:MM")
    return kind.strip(), value.strip()


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="容器内定时任务循环")
    parser.add_argument("--plan", type=_plan_value, action="append", metavar="KIND=HH:MM",
                        help="覆盖默认时刻，可重复")
    parser.add_argument("--once", action="store_true", help="只跑一轮到期检查后退出")
    parser.add_argument("--dry-run", action="store_true", help="打印下次执行时间后退出")
    parser.add_argument("--interval", type=float, default=30, help="轮询秒数（默认 30）")
    return parser.parse_args(argv)


def main(argv=None):
    import dashboard  # local import: pick up the single SCHED_DEF catalogue

    args = _parse_args(argv)
    plan = dict(DEFAULT_PLAN)
    for kind, value in args.plan or ():
        plan[kind] = value
    runner = DockerRunner(dashboard.SCHED_DEF, plan)
    if args.dry_run:
        for kind, at in runner.next_at.items():
            print(f"{kind}\t{runner.definitions[kind][2]}\t{at:%Y-%m-%d %H:%M}")
        return 0
    if args.once:
        runner.tick()
        return 0
    stop = threading.Event()

    def handler(signum, frame):     # noqa: ARG001 - signal 回调签名固定
        stop.set()

    try:
        signal.signal(signal.SIGTERM, handler)
    except (AttributeError, ValueError) as e:
        dashboard._swallow("docker_runner.sigterm", e)
    print("容器内定时循环已启动：" + ", ".join(
        f"{k}={v}" for k, v in runner.plan.items()))
    runner.run(stop, args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
