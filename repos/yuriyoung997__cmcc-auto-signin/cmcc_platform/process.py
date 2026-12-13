"""Process helpers shared by desktop and background entry points."""
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
WINDOWS_NO_WINDOW = 0x08000000


def pythonw():
    """Find an interpreter, avoiding the bundled executable in frozen builds."""
    if getattr(sys, "frozen", False):
        for name in ("pythonw", "python"):
            exe = shutil.which(name)
            if not exe:
                continue
            if name == "python":
                candidate = Path(exe).with_name("pythonw.exe")
                if candidate.exists():
                    return str(candidate)
            return exe
        return ""
    candidate = Path(sys.executable).with_name("pythonw.exe")
    return str(candidate) if candidate.exists() else sys.executable


def popen_task(cmd, *, windows=None, **kwargs):
    """Launch a task without a Windows console or in its own Unix process group."""
    if windows is None:
        windows = sys.platform == "win32"
    if windows:
        return subprocess.Popen(cmd, creationflags=NO_WINDOW, **kwargs)
    return subprocess.Popen(cmd, start_new_session=True, **kwargs)


def _terminate_group(proc, timeout):
    pgid = proc.pid  # popen_task creates a new session with this PID as its PGID.
    try:
        os.killpg(pgid, signal.SIGTERM)
        deadline = time.monotonic() + timeout
        while True:
            proc.poll()
            # The leader can exit while descendants still hold the group's stdout.
            os.killpg(pgid, 0)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                os.killpg(pgid, signal.SIGKILL)
                break
            time.sleep(min(0.1, remaining))
    except ProcessLookupError:
        pass  # The group has already exited.
    try:
        proc.wait(timeout=timeout)  # bounded: never hang the caller on an unkillable child
    except subprocess.TimeoutExpired:
        pass


def terminate(proc, timeout=5, windows=None, *, process_group=False):
    """Stop a child, or its Unix process group if launched by popen_task."""
    if windows is None:
        windows = sys.platform == "win32"
    if windows:
        try:
            r = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=15, creationflags=NO_WINDOW)
        except Exception:
            proc.kill()
            return
        # taskkill 失败（如权限、目标已脱离进程树）且直接子进程还活着：至少杀掉它。
        rc = getattr(r, "returncode", 0)
        poll = getattr(proc, "poll", None)
        if isinstance(rc, int) and rc != 0 and poll is not None and poll() is None:
            proc.kill()
        return
    if process_group:
        _terminate_group(proc, timeout)
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
