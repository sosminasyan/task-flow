"""RECOVERY.md generator (human-facing text)."""
from __future__ import annotations

import os

from .snapshot import DEFAULT_EXCLUDED_DIRS, DEFAULT_FILE_GLOBS, ROOT_GLOBS
from .util import atomic_write_text, human_size, local_str, parse_stamp, utc_now
from .winutil import safe_open_read

KIND_LABEL = {"auto": "auto", "nightly": "nightly", "pre-task": "pre-task", "manual": "manual"}
MAX_PROJECT_PART = 200 * 1024


def read_project_part(root: str) -> str | None:
    p = os.path.join(root, ".project", "recovery.md")
    try:
        if not os.path.isfile(p):
            return None
        with safe_open_read(p, os.path.realpath(root)) as f:
            return f.read(MAX_PROJECT_PART).decode("utf-8", "replace").strip() or None
    except OSError:
        return None


def render(project: dict, backup_dir: str, snaps: list[dict], project_part: str | None, now=None) -> str:
    """snaps: [{"id", "kind", "complete", "bytes", "files"}] oldest first."""
    now = now or utc_now()
    name = project.get("name") or project["id"]
    data = project.get("data") or []
    excl = project.get("exclude") or []
    has_mirror = os.path.isdir(os.path.join(backup_dir, "git-mirror.git"))
    L: list[str] = []
    a = L.append
    a(f"# Recovering project \"{name}\"")
    a("")
    a("This file is generated automatically by the TaskFlow Guard backup guard after every snapshot. "
      "Do not edit it - your changes will be overwritten.")
    a("")
    a("## 1. What this project is")
    a(f"- Name: **{name}**")
    a(f"- id: `{project['id']}`")
    a(f"- Source folder: `{project.get('path')}`")
    a(f"- Backup folder: `{backup_dir}`")
    a(f"- File updated: {local_str(now)} (local time)")
    a("")
    a("## 2. What is in this folder")
    a("- `snapshots\\` - snapshots (manifests: which files the project had and with what content).")
    a("- `objects\\` - file contents (compressed, name = sha256). Useless without the manifests; do not delete.")
    a("- `git-mirror.git\\` - full git history (all branches and tags; deleted branches are not erased; "
      "rewritten history is kept in `refs/rewritten/...`)." if has_mirror else
      "- `git-mirror.git\\` - none (the project had no .git folder).")
    a("- `restore.py` - the restore tool (needs only Python 3.11+, no libraries).")
    a("- `project.json` - the project passport.")
    a("")
    a("**NOT included in snapshots** (these can be recreated):")
    a("- `" + "`, `".join(sorted(d + "/" for d in DEFAULT_EXCLUDED_DIRS)) + "` and `"
      + "`, `".join(DEFAULT_FILE_GLOBS + ROOT_GLOBS) + "`;")
    if excl:
        a("- project exclusions: `" + "`, `".join(excl) + "`;")
    a("- symbolic links and junctions (only recorded in the manifest as `skipped_links`).")
    a("")
    a("How to recreate them: `.git` - from `git-mirror.git` (see below); `node_modules` - `npm install`; "
      "`venv`/`.venv` - `python -m venv .venv` and `pip install -r requirements.txt`; "
      "`dist`/`build`/`.next`/`target` - by building the project; `.project/tf.db` - the plugin rebuilds it from its export.")
    if data:
        a("")
        a("**Heavy data** (" + ", ".join(f"`{d}`" for d in data) + ") is included only in nightly (`nightly`) "
          "and manual (`manual`) snapshots.")
    a("")
    a("## 3. Restore points")
    if not snaps:
        a("No snapshots yet.")
    else:
        a("| Snapshot (id) | Date (local) | Kind | Complete | Files | Size |")
        a("|---|---|---|---|---|---|")
        for s in reversed(snaps):
            a(f"| `{s['id']}` | {local_str(parse_stamp(s['id']))} | {KIND_LABEL.get(s['kind'], s['kind'])} | "
              f"{'yes' if s['complete'] else 'no'} | {s.get('files', 0)} | {human_size(s.get('bytes', 0))} |")
    a("")
    a("\"Complete: no\" means some files could not be read (locked / access denied); the list is in the manifest's `errors` field.")
    a("")
    a("## 4. Quick path")
    a("Tell the agent (Claude) in a new chat:")
    a("")
    a(f"> Restore the project \"{name}\" from the backup `{backup_dir}` into the folder `<WHERE>`: "
      "read RECOVERY.md in that folder and follow it, then check the result using section 7.")
    a("")
    a("Or manually (in this folder):")
    a("```")
    a("python restore.py list")
    a("python restore.py verify --snapshot latest")
    a("python restore.py restore --snapshot latest --to <folder>")
    if has_mirror:
        a("git clone git-mirror.git <folder-for-history>")
    a("```")
    a("")
    a("## 5. Step by step")
    a("**New PC.** Install Python 3.11+ (and Git, if there is a mirror). Copy this backup folder "
      "to the new PC (or connect the disk). Run `python restore.py verify --snapshot latest`, then "
      "`python restore.py restore --snapshot latest --to <new project folder>`.")
    if has_mirror:
        a("To bring back the git history: `git clone git-mirror.git <temporary folder>`, move its `.git` "
          "folder into the restored project, then run `git status` - working files come from the snapshot, history from the mirror.")
    a("")
    a("**Project lost (folder deleted/corrupted).** Do not restore over the old folder: restore "
      "into a new empty one (`--to`), check it, then replace the old one.")
    a("")
    a("**An older version is needed.** Find the date you need in section 3, take its id and run "
      "`python restore.py restore --snapshot <id> --to <folder>`. For a single file/folder add `--only <path>`.")
    a("")
    a("**Data only.** Take the latest nightly snapshot (kind \"nightly\") and run "
      "`python restore.py restore --snapshot <nightly id> --to <folder> --only <data folder>`"
      + (f" (project data: {', '.join(data)})." if data else "."))
    a("")
    a("## 6. Project-specific part")
    if project_part:
        a("_From the project's `.project/recovery.md` file:_")
        a("")
        a(project_part)
    else:
        a("The project-specific part is not filled in (the project has no `.project/recovery.md` file: how to run it, "
          "environment, servers, where to get secrets).")
    a("")
    a("## 7. Checks after restoring")
    a("1. `python restore.py verify --snapshot <id>` - no errors.")
    a("2. The number of files matches the \"Files\" column of the chosen restore point.")
    a("3. The project runs according to the project-specific part (section 6); tests pass.")
    if has_mirror:
        a("4. `git log` shows the expected latest commits; `git status` shows only expected changes.")
    a("")
    a("## 8. Limitations")
    a("- Changes made after the latest restore point are lost.")
    a("- Snapshots contain secrets (for example `.env`) - never publish or send this folder.")
    a("- Links (symlinks/junctions) are not preserved - recreate them by hand.")
    a("- Heavy data is only in nightly and manual snapshots.")
    a("")
    return "\n".join(L)


def write_recovery(project: dict, backup_dir: str, snaps: list[dict], now=None) -> str:
    part = read_project_part(project["path"]) if project.get("path") and os.path.isdir(project["path"]) else None
    text = render(project, backup_dir, snaps, part, now)
    path = os.path.join(backup_dir, "RECOVERY.md")
    atomic_write_text(path, text)
    return path
