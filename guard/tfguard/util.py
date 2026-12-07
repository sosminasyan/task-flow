"""Small shared helpers: time formats, atomic writes, path predicates."""
from __future__ import annotations

import datetime as _dt
import json
import os
import stat
import time
import uuid

UTC = _dt.timezone.utc
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_DIRECTORY = 0x10


# ---------------------------------------------------------------- time
def utc_now() -> _dt.datetime:
    return _dt.datetime.now(UTC)


def iso(dt: _dt.datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> _dt.datetime:
    return _dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def stamp(dt: _dt.datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def parse_stamp(s: str) -> _dt.datetime:
    return _dt.datetime.strptime(s[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def local_str(dt: _dt.datetime | None) -> str:
    if dt is None:
        return "-"
    return dt.astimezone().strftime("%d.%m.%Y %H:%M")


def human_size(n: int | float) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


# ---------------------------------------------------------------- files
def _replace_with_retry(src: str, dst: str, tries: int = 10) -> None:
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            # A reader (e.g. the notifier) may hold the target open briefly.
            if i == tries - 1:
                raise
            time.sleep(0.1)


def atomic_write_bytes(path: str, data: bytes) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".{os.path.basename(path)}.{uuid.uuid4().hex[:12]}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: str, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path: str, obj) -> None:
    atomic_write_bytes(path, json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8"))


def read_json(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def is_reparse(path: str) -> bool:
    """True if path itself is a symlink/junction/any reparse point (never follows)."""
    st = os.lstat(path)
    return is_reparse_stat(st)


def is_reparse_stat(st) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def is_within(child: str, parent: str) -> bool:
    """True if child == parent or child is inside parent (lexical, case-insensitive on Windows)."""
    c, p = norm(child), norm(parent)
    if c == p:
        return True
    p_sep = p if p.endswith(os.sep) else p + os.sep
    return c.startswith(p_sep)


def is_drive_root(path: str) -> bool:
    p = os.path.abspath(path)
    return os.path.dirname(p) == p


def copy_file_atomic(src: str, dst: str) -> None:
    with open(src, "rb") as f:
        data = f.read()
    atomic_write_bytes(dst, data)
