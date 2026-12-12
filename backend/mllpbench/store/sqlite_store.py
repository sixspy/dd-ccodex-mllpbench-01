"""SQLite 访问（线程安全）。

并发口径（mllpbench-01 争用防护）：
- 每个线程持有独立连接（thread-local），杜绝跨线程共享游标导致的
  "cannot start a transaction within a transaction" 与 lastrowid 串号。
- ``isolation_level=None`` 走 autocommit，每条语句独立持久化，
  配合写互斥锁让 INSERT 原子串行；读路径不加锁，WAL 下读写互不阻塞。
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any


class SqliteStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.Lock()

    def connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                isolation_level=None,  # autocommit：语句级原子提交
            )
            conn.row_factory = sqlite3.Row
            # WAL：并发投递下读写互不阻塞；FULL 保证每次提交持久化。
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            self._local.conn = conn
        return conn

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        conn = self.connect()
        # 写操作串行化，消除并发 INSERT 的事务交错；lastrowid 在锁内读取。
        with self._write_lock:
            cur = conn.execute(sql, params)
        return cur

    def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> dict | None:
        row = self.connect().execute(sql, params).fetchone()
        return dict(row) if row else None

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict]:
        rows = self.connect().execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None
