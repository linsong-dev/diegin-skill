# -*- coding: utf-8 -*-
"""跨进程文件锁。

锁由打开的文件句柄持有，进程退出时由操作系统自动释放；不依赖 mtime、TTL
或后台回收线程。锁文件本身可以长期存在，存在≠仍被锁住。
"""
from __future__ import annotations

import os
import time


class FileProcessLock:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self._fh = None

    def acquire(self, attempts: int = 1, retry_delay: float = 0.0) -> bool:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._fh = open(self.path, "a+b")
        self._fh.seek(0, os.SEEK_END)
        if self._fh.tell() == 0:
            self._fh.write(b"\0")
            self._fh.flush()
        total = max(1, int(attempts))
        for attempt in range(total):
            try:
                self._fh.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self._fh.fileno(),
                                fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except (OSError, IOError):
                if attempt + 1 < total and retry_delay > 0:
                    time.sleep(retry_delay)
        self.release()
        return False

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            self._fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            self._fh.close()
        finally:
            self._fh = None

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError("process lock busy: %s" % self.path)
        return self

    def __exit__(self, *_args):
        self.release()
