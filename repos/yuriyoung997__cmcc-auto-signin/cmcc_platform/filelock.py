"""Cross-process file locking on Windows and Unix."""

import os
import time
from contextlib import contextmanager
from pathlib import Path


def _open_lock_file(lock_path, deadline):
    """打开锁文件；Windows 上并发新建同名文件会被短时独占（杀软/删除挂起），重试。

    实测复现：4 进程 × 15 次 update_json 压 30 轮，3 轮有 worker 在
    `open(lock_path, "a+b")` 直接 PermissionError(errno 13) —— 失败点在打开文件、
    不在 msvcrt.locking，所以必须在这里重试，否则调用方丢掉整轮更新。
    """
    delay = 0.01
    while True:
        try:
            return open(lock_path, "a+b")
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.2)


@contextmanager
def file_lock(path, timeout, *, open_lock_file, on_unlock_error):
    """跨进程互斥锁，保护「读整份 → 改自己的 key → 写回」这段临界区。

    原子写只能防半截文件，防不了丢更新：run_all 默认 4 并发，两个号同时
    写 daily_state.json 时后写的会整份覆盖先写的。计划任务与一键签到分属
    不同进程，threading.Lock 也管不到，所以这里用文件锁。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + timeout
    fh = open_lock_file(lock_path, deadline)
    try:
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        while True:
            try:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    # 刻意保留隐式异常上下文；改成 raise ... from e / from None
                    # 会改变 __cause__/__context__ 与调用方看到的 traceback。
                    raise TimeoutError(f"等待文件锁超时：{lock_path}")  # noqa: B904
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError as e:
                on_unlock_error("lock.unlock", e)
    finally:
        fh.close()
