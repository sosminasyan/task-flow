#!/usr/bin/env python3
"""TaskFlow Guard restore tool. Standalone: Python 3.11+ standard library only.

Usage (run inside the "<Name> backups" folder, or pass --dir):
  python restore.py list
  python restore.py verify [--snapshot ID|latest|all]
  python restore.py restore --snapshot ID|latest --to DIR [--only PREFIX]
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sys
import zlib

MANIFEST_RE = re.compile(r"^(\d{8}T\d{6}Z)-([a-z-]+)\.json$")
KIND_LABEL = {"auto": "auto", "nightly": "nightly", "pre-task": "pre-task", "manual": "manual"}


def _local(sid: str) -> str:
    dt = _dt.datetime.strptime(sid[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=_dt.timezone.utc)
    return dt.astimezone().strftime("%d.%m.%Y %H:%M")


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


class Backup:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self.snap_dir = os.path.join(self.root, "snapshots")
        self.obj_dir = os.path.join(self.root, "objects")

    def ids(self) -> list[str]:
        if not os.path.isdir(self.snap_dir):
            return []
        return sorted(n[:-5] for n in os.listdir(self.snap_dir) if MANIFEST_RE.match(n))

    def manifest(self, sid: str) -> dict:
        with open(os.path.join(self.snap_dir, sid + ".json"), encoding="utf-8-sig") as f:
            return json.load(f)

    def resolve(self, spec: str) -> list[str]:
        ids = self.ids()
        if not ids:
            raise SystemExit("No snapshots.")
        if spec == "all":
            return ids
        if spec == "latest":
            for sid in reversed(ids):
                if self.manifest(sid).get("complete"):
                    return [sid]
            return [ids[-1]]
        if spec not in ids:
            raise SystemExit(f"Snapshot {spec} not found. To list snapshots: python restore.py list")
        return [spec]

    def obj(self, h: str) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{64}", h):
            raise ValueError(f"invalid hash {h!r}")
        with open(os.path.join(self.obj_dir, h[:2], h), "rb") as f:
            data = zlib.decompress(f.read())
        if hashlib.sha256(data).hexdigest() != h:
            raise ValueError(f"object {h[:12]}... is corrupted (hash mismatch)")
        return data


def _hashes(entry: dict) -> list[str]:
    return list(entry.get("chunks") or [entry["sha256"]])


def _safe_rel(rel: str) -> list[str]:
    parts = rel.replace("\\", "/").split("/")
    if not rel or rel.startswith(("/", "\\")) or ":" in rel or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"unsafe path in manifest: {rel!r}")
    return parts


def cmd_list(b: Backup, args) -> int:
    ids = b.ids()
    if not ids:
        print("No snapshots.")
        return 0
    print(f"Restore points in {b.root}:")
    print(f"{'id':<32} {'date (local)':<17} {'kind':<14} {'complete':<8} {'files':>7} {'size':>10}")
    for sid in ids:
        try:
            m = b.manifest(sid)
        except (OSError, ValueError) as e:
            print(f"{sid:<32} manifest is unreadable: {e}")
            continue
        st = m.get("stats", {})
        print(f"{sid:<32} {_local(sid):<17} {KIND_LABEL.get(m.get('kind'), m.get('kind')):<14} "
              f"{'yes' if m.get('complete') else 'no':<8} {st.get('files', 0):>7} {_size(st.get('bytes', 0)):>10}")
    return 0


def cmd_verify(b: Backup, args) -> int:
    checked: dict[str, str | None] = {}
    total_bad = 0
    for sid in b.resolve(args.snapshot):
        m = b.manifest(sid)
        bad = []
        for rel, e in m.get("files", {}).items():
            hs = _hashes(e)
            for h in hs:
                if h not in checked:
                    try:
                        b.obj(h)
                        checked[h] = None
                    except FileNotFoundError:
                        checked[h] = "object missing"
                    except (OSError, ValueError, zlib.error) as ex:
                        checked[h] = str(ex)
                if checked[h]:
                    bad.append(f"{rel}: {checked[h]}")
            if e.get("chunks") and not any(checked.get(h) for h in hs):
                w = hashlib.sha256()
                for h in hs:
                    w.update(b.obj(h))
                if w.hexdigest() != e["sha256"]:
                    bad.append(f"{rel}: file hash mismatch")
        print(f"{sid}: {'OK' if not bad else f'{len(bad)} ERRORS'} ({len(m.get('files', {}))} files)")
        for line in bad[:50]:
            print(f"    {line}")
        total_bad += len(bad)
    if total_bad:
        print("Verification FAILED.")
        return 1
    print("Verification passed: all objects are present and hashes match.")
    return 0


def cmd_restore(b: Backup, args) -> int:
    sids = b.resolve(args.snapshot)
    if len(sids) != 1:
        raise SystemExit("For restore, specify a single snapshot (ID or latest).")
    sid = sids[0]
    m = b.manifest(sid)
    dest = os.path.abspath(args.to)
    if os.path.exists(dest) and (not os.path.isdir(dest) or os.listdir(dest)):
        raise SystemExit(f"Destination folder {dest} is not empty. Specify a new or empty folder.")
    only = args.only.replace("\\", "/").strip("/").lower() if args.only else None
    os.makedirs(dest, exist_ok=True)
    n = size = 0
    errors = []
    for rel, e in sorted(m.get("files", {}).items()):
        if only and not (rel.lower() == only or rel.lower().startswith(only + "/")):
            continue
        try:
            parts = _safe_rel(rel)
            target = os.path.join(dest, *parts)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            w = hashlib.sha256()
            tmp = target + ".restore-tmp"
            with open(tmp, "wb") as f:
                for h in _hashes(e):
                    data = b.obj(h)
                    w.update(data)
                    f.write(data)
            if w.hexdigest() != e["sha256"]:
                os.remove(tmp)
                raise ValueError("file hash mismatch")
            os.replace(tmp, target)
            mt = int(e.get("mtime_ns") or 0)
            if mt:
                os.utime(target, ns=(mt, mt))
            n += 1
            size += e.get("size", 0)
        except (OSError, ValueError, zlib.error) as ex:
            errors.append(f"{rel}: {ex}")
    print(f"Snapshot {sid} ({_local(sid)}, {KIND_LABEL.get(m.get('kind'), m.get('kind'))}) restored to {dest}")
    print(f"Files: {n}, size: {_size(size)}" + (f", ERRORS: {len(errors)}" if errors else ""))
    for line in errors[:50]:
        print(f"    {line}")
    if not m.get("complete"):
        print("Warning: the snapshot is incomplete - some files could not be read when it was taken (see errors in the manifest).")
    if m.get("data") and m.get("kind") not in ("nightly", "manual"):
        print("Heavy data (" + ", ".join(m["data"]) + ") exists only in nightly/manual snapshots: "
              "restore it separately with --only.")
    if m.get("skipped_links"):
        print(f"Links (symlinks/junctions) were not saved: {len(m['skipped_links'])} - recreate them.")
    mirror = os.path.join(b.root, "git-mirror.git")
    if os.path.isdir(mirror):
        print("\nGit history: run")
        print(f'  git clone "{mirror}" "{dest}-git"')
        print(f'  then move the folder "{dest}-git\\.git" into "{dest}" and run git status in "{dest}".')
        print("  (.git from the mirror + working files from the snapshot.)")
    return 1 if errors else 0


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="Restore from a TaskFlow Guard backup")
    ap.add_argument("--dir", default=os.path.dirname(os.path.abspath(__file__)),
                    help="the \"<Name> backups\" folder (default: the folder of this file)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list restore points")
    p = sub.add_parser("verify", help="verify integrity")
    p.add_argument("--snapshot", default="latest")
    p = sub.add_parser("restore", help="restore files")
    p.add_argument("--snapshot", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--only", default=None, help="restore only this path (file or folder)")
    args = ap.parse_args(argv)
    b = Backup(args.dir)
    return {"list": cmd_list, "verify": cmd_verify, "restore": cmd_restore}[args.cmd](b, args)


if __name__ == "__main__":
    sys.exit(main())
