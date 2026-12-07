"""SQLite helpers: WAL, busy timeout, tiny migration runner."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path


def now() -> float:
    return time.time()


def iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts if ts is not None else time.time()))


def connect(path: Path, migrations: list[str]) -> sqlite3.Connection:
    """Open (and upgrade) a database. `migrations[i]` brings user_version from i to i+1."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=15000")
    ver = con.execute("PRAGMA user_version").fetchone()[0]
    for i in range(ver, len(migrations)):
        con.execute("BEGIN IMMEDIATE")
        try:
            cur = con.execute("PRAGMA user_version").fetchone()[0]
            if cur == i:  # another process may have done it while we waited
                con.executescript(migrations[i] + f"; PRAGMA user_version={i + 1};")
            if con.in_transaction:
                con.execute("COMMIT")
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
    return con


def rows(con: sqlite3.Connection, sql: str, args: tuple | list = ()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def row(con: sqlite3.Connection, sql: str, args: tuple | list = ()) -> dict | None:
    r = con.execute(sql, args).fetchone()
    return dict(r) if r else None
