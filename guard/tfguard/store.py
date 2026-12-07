"""Content-addressed object store: objects/<2 hex>/<sha256>, zlib level 6."""
from __future__ import annotations

import hashlib
import os
import re
import uuid
import zlib

HASH_RE = re.compile(r"[0-9a-f]{64}\Z")


class ObjectStore:
    def __init__(self, backup_dir: str):
        self.root = os.path.join(backup_dir, "objects")

    def path(self, h: str) -> str:
        return os.path.join(self.root, h[:2], h)

    def has(self, h: str) -> bool:
        return os.path.isfile(self.path(h))

    def put(self, data: bytes, h: str | None = None) -> tuple[str, bool]:
        """Store bytes; returns (sha256, created_new)."""
        h = h or hashlib.sha256(data).hexdigest()
        p = self.path(h)
        if os.path.exists(p):
            return h, False
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = os.path.join(self.root, f".tmp-{uuid.uuid4().hex}")
        try:
            with open(tmp, "wb") as f:
                f.write(zlib.compress(data, 6))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        return h, True

    def get(self, h: str) -> bytes:
        with open(self.path(h), "rb") as f:
            data = zlib.decompress(f.read())
        if hashlib.sha256(data).hexdigest() != h:
            raise ValueError(f"object hash mismatch: {h}")
        return data

    def verify(self, h: str) -> str | None:
        """None if object is fine, otherwise a short error text."""
        try:
            self.get(h)
            return None
        except FileNotFoundError:
            return "object missing"
        except (ValueError, zlib.error) as e:
            return f"corrupted: {e}"
        except OSError as e:
            return f"read error: {e}"

    def all_hashes(self):
        if not os.path.isdir(self.root):
            return
        for sub in os.listdir(self.root):
            d = os.path.join(self.root, sub)
            if len(sub) != 2 or not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                if HASH_RE.match(name):
                    yield name


def entry_hashes(entry: dict) -> list[str]:
    return list(entry.get("chunks") or [entry["sha256"]])


def verify_manifest(store: ObjectStore, manifest: dict, cache: dict | None = None) -> list[str]:
    """Check every object of a manifest exists and matches; also whole-file hash for chunked files."""
    problems = []
    cache = cache if cache is not None else {}
    for rel, entry in manifest.get("files", {}).items():
        hashes = entry_hashes(entry)
        for h in hashes:
            if h not in cache:
                cache[h] = store.verify(h)
            if cache[h]:
                problems.append(f"{rel}: {h[:12]}... {cache[h]}")
        if entry.get("chunks") and not any(cache.get(h) for h in hashes):
            key = ("whole", entry["sha256"])
            if key not in cache:
                hw = hashlib.sha256()
                try:
                    for h in hashes:
                        hw.update(store.get(h))
                    cache[key] = None if hw.hexdigest() == entry["sha256"] else "file hash mismatch"
                except Exception as e:  # noqa: BLE001
                    cache[key] = str(e)
            if cache[key]:
                problems.append(f"{rel}: {cache[key]}")
    return problems
