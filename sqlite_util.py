"""Shared thread-safe SQLite handle with zero-leak connections and change-counter cache invalidation."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import threading


class SqliteHandle:
    """Thread-safe SQLite wrapper using short-lived connections and SQLite's header change counter.

    Using SQLite's 4-byte file change counter (bytes 24..28) + file stat avoids keeping open file
    handles on Windows (preventing WinError 32 during temp cleanup or external backup) while still
    detecting every same-connection and cross-connection/cross-process commit deterministically.
    """

    def __init__(self, path, *, foreign_keys=False):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._foreign_keys = foreign_keys
        self._write_version = 0

    @contextmanager
    def connection(self):
        with self.lock:
            conn = sqlite3.connect(self.path, timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                if self._foreign_keys:
                    conn.execute("PRAGMA foreign_keys=ON")
                with conn:
                    yield conn
                if conn.total_changes:
                    self._write_version += 1
            finally:
                conn.close()

    def version(self):
        with self.lock:
            try:
                with open(self.path, "rb") as fh:
                    st = os.fstat(fh.fileno())
                    if st.st_size < 100:
                        return None
                    fh.seek(24)
                    header = fh.read(8)  # bytes 24..28: change counter, 28..32: page count
                return (self._write_version, st.st_size, header)
            except OSError:
                return None

    def bump(self):
        with self.lock:
            self._write_version += 1

    def close(self):
        with self.lock:
            self._write_version += 1
