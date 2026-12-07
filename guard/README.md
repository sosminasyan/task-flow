# TaskFlow Guard backup guard

A separate program that backs up registered projects and works without Claude and without the plugin.
It runs as SYSTEM via Task Scheduler, so an ordinary user process (including Claude) cannot stop it
or change the backups. It only needs Python 3.11+ (standard library). The detailed specification is in `SPEC.md`.

What it does:
- takes snapshots of project files: every hour (`auto`), at night together with heavy data (`nightly`), and on request (`pre-task`/`manual`).
  Snapshots are incremental; identical content is stored only once;
- mirrors the git history into `git-mirror.git`. Deleted branches stay there; rewritten history goes to `refs/rewritten/...`;
- rotates snapshots (24 h, yesterday, the day before yesterday, ~4 and ~7 days ago) and cleans up unused objects;
- raises alerts (toast notifications) and can check that other backup folders stay fresh (watches);
- after every snapshot writes `RECOVERY.md` (recovery instructions) and `restore.py` into the backup folder.

## Installation

In PowerShell, from this folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1                          # backups go to C:\TaskFlowBackups
powershell -ExecutionPolicy Bypass -File .\install.ps1 -BackupRoot E:\Backups   # recommended: a different disk
```

The default backup root is `C:\TaskFlowBackups`. It is better to keep backups on a different disk than your projects
(a second drive or an external disk), so pass `-BackupRoot` if you have one.

The installer asks for administrator rights itself. It copies the program to `C:\Program Files\TaskFlowGuard\`,
creates `C:\ProgramData\TaskFlowGuard\` with the required permissions, registers the "TaskFlowGuard" and "TaskFlowGuard Watchdog" tasks,
enables notifications for the current user and waits for the first report.

Uninstall: `.\uninstall.ps1`. Backups and `C:\ProgramData\TaskFlowGuard` are kept.

## Registering a project

Put a JSON file into `C:\ProgramData\TaskFlowGuard\requests\`: first write it as `*.tmp`, then rename it to `*.json`.
Or use the command:

```powershell
cd "C:\Program Files\TaskFlowGuard"
python -m tfguard request '{"action":"register","id":"ab12cd34ef56","name":"My Project","path":"C:\\Projects\\MyProject","data":["data"],"exclude":["*.log"]}'
python -m tfguard request '{"action":"snapshot","id":"ab12cd34ef56","kind":"pre-task","reason":"before a task"}'
```

Accepted requests go to `requests\done\`. Rejected ones go to `requests\rejected\` together with a `*.reason.json` file that states the reason.

## Watching other backup folders (optional)

The backup guard can also alert you when another backup folder (for example, backups made by another program) stops
getting fresh files. The installer creates `config.json` with an empty `watches` list; add entries there by hand
(as administrator):

```json
"watches": [{"name": "Other App", "path": "C:\\TaskFlowBackups\\Other App backups", "max_age_hours": 60}]
```

A `watch-stale` alert is raised if the newest file or folder there is older than `max_age_hours`. Watched folders are only read, never changed.

## Checking the state

```powershell
cd "C:\Program Files\TaskFlowGuard"
python -m tfguard status      # is the backup guard running, projects, latest snapshots, alerts
python -m tfguard list        # projects and their snapshots
python -m tfguard verify <id> # verify the integrity of all snapshots of a project
```

Log: `C:\ProgramData\TaskFlowGuard\logs\guard.log`.
Selftest in a temporary folder that does not touch real data: `python -m tfguard selftest`.

## Restoring

Open the `<backup_root>\<Name> backups\` folder and read `RECOVERY.md`. It lists the restore points and gives step-by-step instructions.
In short:

```powershell
python restore.py list
python restore.py verify --snapshot latest
python restore.py restore --snapshot latest --to C:\Restored\MyProject
git clone git-mirror.git C:\Restored\MyProject-git   # git history
```

If you ask the agent in a new chat to "restore the project using RECOVERY.md from the folder ...", it will do it by itself.

## Development and tests

```powershell
python -m pytest guard/tests -q
```

For tests and development everything can be overridden with the `TFGUARD_HOME` variable (state directory) and the fields of `config.json`.
If `TFGUARD_HOME` is set, backups go to `%TFGUARD_HOME%\backups` by default, never to the real backup root (`C:\TaskFlowBackups`).
