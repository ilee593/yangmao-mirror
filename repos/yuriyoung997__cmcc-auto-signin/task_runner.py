# -*- coding: utf-8 -*-
"""后台任务运行器：全局单任务槽 + 日志缓冲 + 子进程生命周期。

数据目录默认由平台层解析，构造独立实例时也可以注入。
"""

import contextlib
import json
import os
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from cmcc_platform.paths import dashboard_data_dir, dashboard_data_root
from cmcc_platform.process import popen_task, terminate
from common import RUN_SCRIPT_FLAG, _swallow, update_json

IS_WIN = os.name == "nt"

RUNS_LOCK = threading.Lock()


def append_run(label: str, sec: float, ok: bool, partial: tuple = None):
    """记一条运行。partial=(成功数, 总数) 时表示"部分成功"，区别于全军覆没的失败。"""
    def mutate(runs):
        rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "label": label, "sec": round(sec, 1), "ok": ok}
        if partial and partial[1] > 1 and 0 < partial[0] < partial[1]:
            rec["partial"] = [partial[0], partial[1]]
        runs.append(rec)
        del runs[:-500]
    with RUNS_LOCK:
        update_json(dashboard_data_dir() / "runs.json", mutate, default=[], indent=0)


class TaskRunner:
    LOG_KEEP = 4000
    # 只兜「进程卡死」：给足余量，批量多账号、大间隔消消乐都远低于此。0 = 不限时。
    DEFAULT_STEP_TIMEOUT = 6 * 3600

    def __init__(self, persist_path=None, data_root=None):
        self.logs = deque(maxlen=self.LOG_KEEP)
        self.seq = 0
        self._log_lock = threading.Lock()
        self._state_lock = threading.Lock()   # 只护状态字段，绝不在锁内等进程
        self._reap_lock = threading.Lock()    # 终止期间不许读线程回收子进程（防 PID 复用）
        self._step_token = None               # 当前步骤身份；输出读完即清空
        self.running = False
        self.label = ""
        self.proc = None
        self._parser = None   # (fn, key) 完成后解析输出
        self._buf = []
        self._cancel = threading.Event()
        try:
            timeout = float(os.environ.get("CMCC_TASK_STEP_TIMEOUT_SECONDS", self.DEFAULT_STEP_TIMEOUT))
        except ValueError:
            timeout = self.DEFAULT_STEP_TIMEOUT
        if timeout <= 0:
            timeout = None
        elif timeout > threading.TIMEOUT_MAX:
            timeout = self.DEFAULT_STEP_TIMEOUT
        self._step_timeout_seconds = timeout
        # 子进程 cwd 落在数据根目录。
        self._data_root = data_root or dashboard_data_root
        # 日志落盘：控制台重启后「日志」页还能看到上次跑的输出，
        # 不然今天跑了十几次，打开日志页却是一整块空白。
        self._persist = Path(persist_path) if persist_path else None
        self._plock = threading.Lock()
        self._load_persisted()

    def _load_persisted(self):
        if not self._persist:
            return
        try:
            lines = self._persist.read_text(encoding="utf-8").splitlines()[-self.LOG_KEEP:]
        except (OSError, ValueError):
            return
        rows = []
        for raw in lines:
            try:
                r = json.loads(raw)
                rows.append({"t": str(r["t"]), "line": str(r["line"])})
            except Exception as e:
                _swallow("log.replay", e)
                continue
        with self._log_lock:
            for r in rows:
                self.seq += 1
                self.logs.append({"seq": self.seq, **r})
        # 启动时顺手截短，文件不会无限长
        try:
            self._persist.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        except (OSError, ValueError) as e:
            _swallow("log.truncate", e)

    def push(self, line: str):
        stamp = datetime.now().strftime("%m-%d %H:%M:%S")
        txt = line.rstrip("\n")
        with self._log_lock:
            self.seq += 1
            row = {"seq": self.seq, "t": stamp, "line": txt}
            self.logs.append(row)
        if self._persist:
            try:
                with self._plock, self._persist.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": row["t"], "line": row["line"]}, ensure_ascii=False) + "\n")
            except Exception as e:
                # 写不进磁盘时，界面上仍能看到（在内存里），但重启就丢了。
                # 以前这里静默 pass，日志缺一段完全没人知道。
                _swallow("log.persist", e)

    def logs_since(self, since: int) -> list:
        with self._log_lock:
            return [l for l in self.logs if l["seq"] > since]

    def start(self, label, cmd, parser=None, shell=False):
        return self.start_sequence(label, [(cmd, parser)], shell=shell)

    def start_sequence(self, label, steps, shell=False):
        """顺序跑多条命令，共用一个运行槽与日志缓冲。

        steps = [(cmd, parser), ...]，parser 为 (fn, key) 或 None。
        「刷新全部账号状态」就是逐号 dry-run，不必再另起一套线程去掏内部字段。
        """
        with self._state_lock:
            if self.running:
                return False
            self._cancel.clear()
            self.running = True
            self.label = label
            try:
                self.push(f"▶ {label}")
                threading.Thread(target=self._run_steps, args=(steps, shell), daemon=True).start()
            except Exception:
                self.label = ""
                self.running = False
                raise
        return True

    def _step_timeout(self, cmd):
        # 源码和冻结版分别用 python script.py、exe --run-script script.py。
        if isinstance(cmd, (list, tuple)) and "--dry-run" not in cmd:
            script_index = 2 if len(cmd) > 1 and cmd[1] == RUN_SCRIPT_FLAG else 1
            if len(cmd) > script_index:
                script = Path(cmd[script_index]).name
                if script == "cmcc_seckill.py" and "--once" not in cmd:
                    return None
                if script == "run_all.py" and ("--seckill" in cmd or "--seckill-only" in cmd):
                    return None
        return self._step_timeout_seconds

    def _timeout_step(self, token, timeout):
        with self._state_lock:
            # 步骤输出读完时 token 已清空：刚好结束的步骤不会被误判超时。
            if self._step_token is not token or self._cancel.is_set():
                return
            self._cancel.set()
            proc = self.proc
            self.push(f"[超时] 当前步骤已运行 {timeout:g} 秒，正在停止任务")
        self._kill_step(proc)

    def _run_one(self, cmd, shell) -> int:
        """跑一条命令并把输出推进日志；返回退出码。"""
        self.push("$ " + (" ".join(map(str, cmd)) if isinstance(cmd, list) else str(cmd)))
        proc = timer = None
        try:
            timeout = self._step_timeout(cmd)
            proc = popen_task(cmd, cwd=str(self._data_root()), shell=shell,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, windows=IS_WIN)
            with contextlib.closing(proc.stdout):
                token = object()
                with self._state_lock:
                    self.proc = proc
                    self._step_token = token
                    stop_now = self._cancel.is_set()
                    if not stop_now and timeout is not None:
                        timer = threading.Timer(timeout, self._timeout_step, args=(token, timeout))
                        timer.daemon = True
                        timer.start()
                if stop_now:            # Popen 返回前就点了停止
                    self._kill_step(proc)
                for raw in iter(proc.stdout.readline, b""):
                    line = raw.decode("utf-8", errors="replace")
                    self._buf.append(line)
                    self.push(line)
                with self._state_lock:
                    self._step_token = None     # 输出已读完：此后的超时回调一律作废
                with self._reap_lock:           # 终止进行中时等它结束再回收
                    return proc.wait()
        except Exception as e:
            self.push(f"[异常] {e}")
            if proc is not None and not self._cancel.is_set():
                self._kill_step(proc)
            return -1
        finally:
            with self._state_lock:
                if timer is not None:
                    timer.cancel()
                self._step_token = None
                self.proc = None

    def _run_steps(self, steps, shell):
        rc = -1
        t0 = time.time()
        label = self.label
        succeeded = 0        # 成功命令数（用于区分"部分成功"和"全失败"）
        ran = 0
        try:
            for cmd, parser in steps:
                # 点「停止」后剩余步骤不再执行：早先只杀当前子进程，
                # 循环会接着跑下一个账号，看起来就是「停不下来」。
                if self._cancel.is_set():
                    self.push("■ 已停止，剩余步骤不再执行")
                    break
                self._buf = []
                rc = self._run_one(cmd, shell)
                ran += 1
                if rc == 0 and not self._cancel.is_set():
                    succeeded += 1
                text = "".join(self._buf)
                if parser and text and not self._cancel.is_set():
                    try:
                        fn, key = parser
                        fn(key, text)
                    except Exception as e:
                        self.push(f"[解析统计失败] {e}")
                if self._cancel.is_set():
                    self.push("■ 已停止")
                    break
        finally:
            with self._state_lock:
                if self._cancel.is_set() and rc == 0:
                    rc = -1
                try:
                    append_run(label, time.time() - t0, rc == 0 and succeeded == ran,
                               (succeeded, ran) if ran > 1 else None)
                except Exception as e:
                    _swallow("run.append", e)
                try:
                    self.push(f"■ 完成（退出码 {rc}，耗时 {time.time()-t0:.1f}s）\n")
                finally:
                    self.label = ""
                    self.running = False

    @staticmethod
    def _terminate(proc):
        try:
            terminate(proc, windows=IS_WIN, process_group=True)
        except Exception as e:
            _swallow("proc.kill", e)

    def _kill_step(self, proc):
        """在状态锁之外终止子进程（可能耗时数秒）。

        持 _reap_lock：读线程此时无法 wait() 回收，PID 不会被系统复用；
        已回收（returncode 为整数）的进程不再发信号。
        """
        if proc is None:
            return
        with self._reap_lock:
            if isinstance(getattr(proc, "returncode", None), int):
                return
            self._terminate(proc)

    def request_stop(self):
        """请求停止并返回任务名称，空闲时返回 None。"""
        with self._state_lock:
            if not self.running and self.proc is None:
                return None
            self._cancel.set()
            proc, label = self.proc, self.label
        self._kill_step(proc)
        return label

    def kill(self) -> bool:
        """返回是否已受理停止，包括子进程尚未登记的任务。"""
        return self.request_stop() is not None


# 兼容出口：老代码按模块级常量引用（dashboard.DEFAULT_STEP_TIMEOUT）。
DEFAULT_STEP_TIMEOUT = TaskRunner.DEFAULT_STEP_TIMEOUT

_console_dir = dashboard_data_dir()
_console_dir.mkdir(parents=True, exist_ok=True)
RUNNER = TaskRunner(_console_dir / "console.log")
