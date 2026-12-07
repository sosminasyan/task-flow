# Backup guard (TaskFlow Guard) - specification

A standalone program. Works without Claude and without the plugin. Python 3.11, **standard library only** (ctypes for WinAPI). OS: Windows 10/11. Code, comments and human-facing texts (RECOVERY.md, alerts, CLI output) are in English.

## Goal
Any registered project can be restored at any moment with minimal loss (code + data), using a single instruction file `RECOVERY.md` and an agent. Claude (an ordinary user process without administrator rights) cannot stop the backup guard or change or delete the backups.

## Layout
| What | Where | Who writes |
|---|---|---|
| Program | `C:\Program Files\TaskFlowGuard\` (package `tfguard`, `notify.pyw`) | administrators only |
| State | `C:\ProgramData\TaskFlowGuard\` | SYSTEM |
| ├ `config.json` | settings (backup_root, intervals, watches, replicas) | admin |
| ├ `projects.json` | project registry | SYSTEM |
| ├ `requests\` | incoming requests | Users: may only create files |
| ├ `requests\done\`, `requests\rejected\` | processed requests with the reason | SYSTEM |
| ├ `status\health.json`, `status\<project_id>.json` | state | SYSTEM, Users read |
| ├ `alerts\*.json` | alerts | SYSTEM, Users read |
| └ `logs\guard.log` (rotation 5×2 MB) | log | SYSTEM |
| Project backups | `<backup_root>\<Name> backups\` | SYSTEM; the owner can only read |

`backup_root` defaults to `C:\TaskFlowBackups` (a folder on a different disk than the projects is recommended; set it with `install.ps1 -BackupRoot`). The backup guard **never touches** other folders there (for example backup folders of other programs).

For tests and development everything can be overridden: the `TFGUARD_HOME` variable (state directory) and the fields of `config.json`. If `TFGUARD_HOME` points to a custom directory, `backup_root` defaults to `%TFGUARD_HOME%\backups`, never to the real backup root. Tests run entirely in temporary folders, without administrator rights.

## Project backup folder
```
<Name> backups\
  project.json          - id, name, source path, when registered
  git-mirror.git\       - bare mirror of the history (if the project has .git)
  objects\ab\<sha256>   - file contents (zlib), content-addressed
  snapshots\<UTC yyyymmddTHHMMSSZ>-<kind>.json - snapshot manifests
  RECOVERY.md           - auto-generated recovery instructions
  restore.py            - standalone restore tool (single file, stdlib)
```

## Requests (the only way Claude can influence the backup guard)
A JSON file in `requests\` (any name, `*.json`; write it under a temporary `*.tmp` name and then rename it):
```json
{"action": "register", "id": "ab12cd34ef56", "name": "My Project", "path": "C:\\Projects\\MyProject",
 "data": ["data", "db.sqlite3"], "exclude": ["*.log"], "interval_min": 60}
{"action": "snapshot", "id": "ab12cd34ef56", "kind": "pre-task", "reason": "before task X"}
```
- `register` - add or update a project (a repeated request with the same id updates the name/path/lists). `data` - relative paths of heavy data (captured only by the nightly snapshot). `exclude` - glob patterns in addition to the standard ones.
- `snapshot` - take a snapshot now (outside the schedule).
- There is **no** way to remove a project via requests. Only with the admin command `tfguard remove <id>` (backups are not deleted).

### Request checks (the backup guard runs as SYSTEM - requests must not allow privilege escalation)
A request is rejected (file -> `rejected\` + reason) if:
- the JSON is invalid, the action is unknown, the id is not `[a-z0-9]{6,32}`, the name is empty or contains `\ / : * ? " < > |` or `..`;
- `path` is not absolute, does not exist, is not a directory, or is itself a reparse point (symlink/junction);
- `path` is inside `%SystemRoot%`, `%ProgramFiles%`, `%ProgramFiles(x86)%`, `%ProgramData%`, the backup guard's state directory, `backup_root`, or is a drive root;
- `path` is inside `C:\Users\<X>\` and the owner of the request file is not user X (compared by profile SID; implemented via the owner of the profile directory);
- the owner (owner SID) of the `path` directory ≠ the owner of the request file, except when the directory owner is the Administrators group (S-1-5-32-544) and the request author is a member of it (membership may be checked in a simplified way: accept if the directory owner is Administrators and the path is not in a forbidden location);
- `data`/`exclude` items point outside the root (`..`, absolute paths).
The file owner is obtained via `GetNamedSecurityInfoW` (ctypes). In tests (no Windows ACL environment) the owner check is replaced by an injected function.

While walking files, **never follow** symlinks/junctions (skip reparse points and record them in the manifest as `skipped_links`).

## Snapshot
1. Walk the project root. Standard exclusions: `.git/` (history goes to the mirror), `node_modules/`, `venv/`, `.venv/`, `__pycache__/`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `*.pyc`, `dist/`, `build/`, `.next/`, `target/`, `*.tmp`, `Thumbs.db`, and also `.project/tf.db*` (rebuilt from its export). Plus the project's `exclude`. `data` paths are included only in `nightly` and `manual` snapshots.
2. Incremental: if a file has the same `size` and `mtime_ns` as in the previous manifest, its hash is not recomputed.
3. Storage: sha256 -> `objects/<2 hex>/<hash>` (zlib level 6, written to a temporary file + `os.replace`). Files > 32 MiB are split into fixed 4 MiB chunks, each chunk is a separate object; the manifest lists the chunk hashes.
4. SQLite files (header `SQLite format 3\0`) are copied via `sqlite3.Connection.backup()` into a temporary file, and that consistent copy is stored. If the backup fails - plain read + a note in `errors`.
5. Locked/unreadable files: 3 attempts with a pause, then an entry in the manifest's `errors`. A snapshot with errors is marked `"complete": false` but kept; an alert is raised if the same file is unreadable in 3 snapshots in a row.
6. New objects are verified (read, decompress, compare sha256) before the manifest is written.
7. The manifest is written **last**, atomically. Format:
```json
{"format": 1, "id": "20261205T140000Z-auto", "project_id": "...", "project_name": "...", "root": "C:\\Projects\\MyProject",
 "created_utc": "...", "kind": "auto|nightly|pre-task|manual", "complete": true,
 "files": {"rel/path.py": {"size": 1, "mtime_ns": 1, "sha256": "..." }, "big.bin": {"size": 1, "mtime_ns": 1, "chunks": ["..."], "sha256": "..."}},
 "errors": [], "skipped_links": [], "git": {"head": "...", "mirror": "ok|none|error: ..."},
 "stats": {"files": 0, "bytes": 0, "new_objects": 0, "new_bytes": 0, "seconds": 0}}
```
8. If nothing changed since the previous snapshot (same set of files and hashes and the same git head), no new manifest is created; only `status` is updated.

## Git mirror
If `<root>\.git` exists: bare repository `git-mirror.git` (created on the first run; `receive.denyDeletes=true`, `receive.denyNonFastForwards=true`, `gc.auto=0`).
`git -c safe.directory=* --git-dir <mirror> fetch <root> "refs/heads/*:refs/heads/*" "refs/tags/*:refs/tags/*"` - **without `+` and without `--prune`**: deleted branches stay, rewritten ones do not overwrite the old ones. For rejected (non-fast-forward) branches: force-save the new version to `refs/rewritten/<UTC ts>/<branch>` and raise a "history rewritten" alert. The backup guard runs no other git commands in the project directory. git is looked up in `C:\Program Files\Git\cmd\git.exe`, then in PATH; no git - `mirror: "none"` + one alert.

## Schedule (loop)
A long-running process `python -m tfguard run`: a single instance (lock file via `msvcrt.locking`), a tick every 30 s:
1. process requests;
2. for each project: if ≥ `interval_min` (default 60) has passed since the last check - an `auto` snapshot; on the first tick after 03:00 local time, if there was none today yet - a `nightly` snapshot (with `data`);
3. rotation and garbage collection (once an hour);
4. watches (once an hour);
5. update `status\health.json` (tick time, version, projects, latest snapshots, errors).
Any exception while processing one project is logged and does not stop the loop. An unavailable project root (disk disconnected) is not an error for the first 24 h, then an alert is raised.

Priority: at startup `SetPriorityClass(IDLE_PRIORITY_CLASS)` + `PROCESS_MODE_BACKGROUND_BEGIN` (low CPU, disk and memory priority): when the PC is idle it works at full speed; when the user is gaming or working it yields.

## Rotation
Keep: all snapshots from the last 24 h (but no more than one per hour, except `pre-task`/`manual`); the newest complete snapshot for "yesterday", "the day before yesterday", the one closest to 4 days ago (window 3-5), and the one closest to 7 days ago (window 6-8). Always keep at least the 2 latest complete snapshots, however old they are. Other manifests are deleted. Garbage collection: delete objects that no remaining manifest references and that are older than 24 h. The git mirror is never cleaned.

## Alerts
`alerts\<code>.json`: `{"code","level":"warn|error","project","text","first_utc","last_utc","count","resolved":false}`. One alert per code (updated, not duplicated); when the problem goes away - `resolved: true`. Codes: `snapshot-failed`, `file-unreadable`, `history-rewritten`, `root-missing`, `no-git`, `disk-low` (free < 5 GB or < 5%), `watch-stale`, `request-rejected`, `guard-restarted`.
`notify.pyw` (runs as the user, autostart via HKCU Run): once a minute reads `alerts\` and shows a Windows toast for new/updated unresolved alerts (PowerShell + WinRT `ToastNotificationManager`, no third-party modules; the toast itself respects Do Not Disturb / game mode). What has already been shown is kept in `%LOCALAPPDATA%\TaskFlowGuard\seen.json`. It also alerts if `health.json` is older than 15 minutes ("backup guard is not running"). Extension point: `config.json -> notifiers` (for future channels such as Telegram; not implemented now, unknown types are ignored).

## Watches
Optional freshness checks for other backup folders (for example, backups made by another program). Add them to `config.json` by hand:
`config.json -> watches: [{"name": "Other App", "path": "C:\\TaskFlowBackups\\Other App backups", "max_age_hours": 60}]` - a `watch-stale` alert is raised if the newest item (file or folder, by mtime) is older than the threshold. Read-only. The installer creates an empty `watches` list.

## Replicas (optional)
`config.json -> replicas: ["F:\\backups-copy"]`: after a snapshot, new objects, manifests, RECOVERY.md and restore.py are copied to `<replica>\<Name> backups\` (if the path is available; if not - skipped without an error, alert after 7 days). The git mirror is not copied with `git push --mirror`; it uses the same safe `fetch` from the main mirror.

## RECOVERY.md (own template, generated after every snapshot)
Sections: 1) what the project is, where it comes from, id, when updated; 2) what is in the folder, what is included in snapshots and what is not (exclusions) and how to recreate it; 3) list of restore points (local date, kind, complete or not, size); 4) quick path: a ready-made phrase for the agent in a new chat + the commands `python restore.py list|verify|restore --snapshot latest --to <folder>` and `git clone git-mirror.git <folder>`; 5) step by step: new PC / project lost / older version needed / restore data only; 6) **project-specific part** - the content of `<root>\.project\recovery.md` if present (how to run, environment, servers, where to get secrets; maintained by the project itself); if the file is missing - a note "the project-specific part is not filled in"; 7) checks after restoring; 8) limitations (changes after the latest restore point are lost; snapshots contain `.env` secrets - never publish the folder). Plain language, no filler.

## restore.py (standalone, copied into the backup folder)
`list` - restore points; `verify [--snapshot ID|latest|all]` - all objects exist and hashes match; `restore --snapshot ID|latest --to DIR [--only PREFIX]` - restore files (the destination directory must be empty or not exist; mtime is restored), ending with a hint about `git clone` of the mirror and combining them (`.git` from the mirror + working files from the snapshot). Does not depend on the tfguard package.

## CLI (`python -m tfguard ...`)
`run` (loop), `tick` (single pass), `status` (human-readable), `request <json|file>` (queue a request - a convenience for scripts), `list`, `verify <id>`, `remove <id>` (admin only), `selftest` (create a temporary project, take a snapshot, restore it, compare).

## Installation
`install.ps1` (self-elevates via `Start-Process -Verb RunAs`; parameter `-BackupRoot`, default `C:\TaskFlowBackups`):
1. find a system-wide `python.exe` (not from `WindowsApps`), require ≥ 3.11;
2. copy `tfguard\`, `notify.pyw`, `restore.py` to `C:\Program Files\TaskFlowGuard\`;
3. create `C:\ProgramData\TaskFlowGuard\` and its ACL (icacls): root - SYSTEM:F, Administrators:F, Users:RX; `requests\` - additionally Users may create files and write data only into files they created (`(OI)(CI)` must not allow deleting others' files; `Users:(CI)(WD,AD)` + `CREATOR OWNER:(OI)(IO)(M)` works); `config.json` - not writable by Users;
4. `config.json`, if missing: backup_root and an empty `watches` list;
5. Task Scheduler tasks as SYSTEM, RunLevel Highest: **"TaskFlowGuard"** - triggers: at startup + every 5 minutes indefinitely; `MultipleInstances IgnoreNew`; restart on failure 3 times every 1 min; no time limit; runs on battery; **"TaskFlowGuard Watchdog"** - every 15 minutes `python -m tfguard watchdog`: if `health.json` is older than 10 minutes, kill the hung backup guard process (by PID from lock/health) and start the task again, alert `guard-restarted`;
6. autostart of `notify.pyw` for the user who started the installation (HKCU Run via their SID in HKU, if elevation switched the user), and start it right away;
7. start the task, wait for a fresh `health.json`, print the result.
`uninstall.ps1` - remove the tasks and autostart, delete the program; **backups and ProgramData are not touched**.
Permissions on the `<Name> backups` folders created by the backup guard: inheritance disabled; SYSTEM:F, Administrators:F, project owner (SID of the request author): RX. (Skipped in tests.)

## Tests (`guard/tests/`, pytest, no administrator rights)
Minimum: snapshot -> restore via `restore.py` -> byte-for-byte comparison; incremental behaviour (a second snapshot without changes is not created; a changed file yields 1 new object); large files in chunks; an SQLite file is captured consistently; exclusions and `data` only in nightly; reparse points are not followed (if the test can create a symlink - otherwise skip); rotation with synthetic dates; garbage collection does not touch needed objects; request checks (all rejection reasons); git mirror: normal fetch, a deleted branch stays, rewritten history -> `refs/rewritten/...` + alert; an interrupted snapshot (no manifest) is invisible and does not interfere with the next one; alerts: one per code, resolved; watches; generated RECOVERY.md contains the restore points and the project-specific part.

## Quality
Atomic writes everywhere (tmp + `os.replace`). No deletions outside `objects\` and `snapshots\` of its own projects. Logs contain no file contents and no secrets. Times in manifests are UTC; for humans - local time.
