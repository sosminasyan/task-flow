"""Security core: commands that never run silently. No model involved, no database.

`deny`  — history-destroying git commands and deleting `.git`: refused outright.
`ask`   — the owner must confirm in the app's own dialog (not by talking to the model):
          threats to the system, loss of data, messages to real people, payments,
          anything touching the backup guard, and rewriting the plugin's own guard files.

2.1: the rules look at the COMMAND, not at any text. A command line is cut into simple commands
(`;`, `&&`, `||`, `|`, new lines); quoted text and here-document bodies are set aside, so
`git commit -m "clean up"` or a file that mentions a Scheduler command is not a threat.
Text handed to a shell or an interpreter (`bash -c "…"`, `python -c "…"`) is checked as a command too.
Reading never needs a confirmation.

Threat model: an agent's honest mistake, not an adversary. The list catches the usual ways to lose
history, data or the system; it is not a sandbox. This file and the guard are the part the system may
NOT loosen on its own.
"""
from __future__ import annotations

import os
import re

_F = re.IGNORECASE

# ---------- protected files of the plugin's own guard ----------
PROTECTED_FILES = re.compile(
    r"(lib[\\/]tf[\\/](safety|hooks|routing)\.py\b|\bplugin[\\/]hooks[\\/]hooks\.json\b|"
    r"[\\/]guard[\\/](tfguard|install\.ps1|uninstall\.ps1|restore\.py)|TaskFlowGuard|"
    r"\.claude[\\/]settings(\.local)?\.json\b|[\\/]\.git[\\/])", _F)

# ---------- splitting a command line ----------
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][\w]*)\1")
_PS_HERE = re.compile(r"@(['\"])\r?\n.*?\r?\n\1@", re.S)
_QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
_SEP = re.compile(r"\|\||&&|[;|\n]|(?<![>\d])&(?!>)")

DEL_CMDS = {"rm", "rmdir", "rd", "del", "erase", "remove-item", "ri"}
SHELLS = {"bash", "sh", "zsh", "cmd", "powershell", "pwsh", "wsl"}
INTERPRETERS = {"python", "python3", "py", "node", "perl", "ruby"}
TEXT_CMDS = {"git", "echo", "printf", "write-output", "write-host", "set-content", "out-file", "add-content", "cat", "tee",
             "type", "gh", "grep", "rg", "findstr", "select-string"}


def _heredocs(cmd: str) -> tuple[str, list[tuple[str, str]]]:
    """Cut here-document bodies out. Returns (command without bodies, [(opening line, body)])."""
    lines = cmd.split("\n")
    out, bodies, i = [], [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        m = _HEREDOC.search(line)
        i += 1
        if m:
            tag, body = m.group(2), []
            while i < len(lines) and lines[i].strip() != tag:
                body.append(lines[i])
                i += 1
            i += 1                                       # the closing tag
            bodies.append((line, "\n".join(body)))
    return "\n".join(out), bodies


class _Seg:
    """One simple command: its name, its words (quotes restored, without the quote marks) and its raw text."""

    def __init__(self, bare: str, quotes: list[str]):
        self.bare = bare.strip()
        self.quotes = quotes
        words = self.bare.split()
        while words and (words[0] in ("&", ".", "sudo", "exec", "time", "call") or re.match(r"^\w+=\S*$", words[0])):
            words = words[1:]
        self.words = [self._restore(w) for w in words]
        name = self.words[0] if self.words else ""
        name = re.split(r"[\\/]", name.strip("'\""))[-1].lower()
        self.name = re.sub(r"\.(exe|cmd|bat)$", "", name)
        self.raw = self._restore(self.bare)
        self.quoted = [quotes[int(n)] for n in re.findall(r"\x00(\d+)\x00", self.bare)]

    def _restore(self, s: str) -> str:
        return re.sub(r"\x00(\d+)\x00", lambda m: self.quotes[int(m.group(1))], s)


def _segments(cmd: str) -> list[_Seg]:
    quotes: list[str] = []

    def keep(m: re.Match) -> str:
        quotes.append(m.group(0)[1:-1])
        return f"\x00{len(quotes) - 1}\x00"

    bare = _QUOTED.sub(keep, cmd)
    bare = re.sub(r"\d?>&\d", " ", bare)                 # 2>&1 is no separator
    return [_Seg(s, quotes) for s in _SEP.split(bare) if s.strip()]


# ---------- git ----------
_GIT_OPT_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
_MOVES_HEAD = re.compile(r"^(HEAD|@)?([~^]\d*)+$|^(HEAD|@)([~^]\d*)+$|^[0-9a-f]{7,40}$|^HEAD@\{|^ORIG_HEAD$|^origin/", re.I)


def _git(seg: _Seg) -> str | None:
    w = seg.words[1:]
    i = 0
    while i < len(w) and w[i].startswith("-"):
        i += 2 if w[i] in _GIT_OPT_ARG else 1
    if i >= len(w):
        return None
    sub, args = w[i].lower(), w[i + 1:]
    short = "".join(a[1:] for a in args if re.match(r"^-[A-Za-z]+$", a))      # clustered short flags: -fu, -df
    long_ = {a.split("=")[0].lower() for a in args if a.startswith("--")}
    plain = [a for a in args if not a.startswith("-")]
    if sub == "push":
        if long_ & {"--force", "--force-with-lease", "--force-if-includes"} or "f" in short or any(a.startswith("+") for a in plain):
            return "a forced push rewrites history"
        if "--delete" in long_ or "d" in short or any(a.startswith(":") for a in plain):
            return "deleting a branch or tag on the server"
        if long_ & {"--mirror", "--prune"}:
            return "a push that deletes branches on the server"
    elif sub == "reset":
        if "--hard" in long_:
            return "reset --hard wipes unsaved work"
        if any(_MOVES_HEAD.match(a) for a in plain if a.upper() != "HEAD"):
            return "a reset to another commit rewrites the branch history"
    elif sub == "rebase":
        return "rebase rewrites history"
    elif sub == "commit" and "--amend" in long_:
        return "amend rewrites the last commit"
    elif sub == "branch" and ("D" in short or "f" in short or "--force" in long_ or "M" in short):
        return "forced deletion or overwrite of a branch"
    elif sub == "tag" and ("d" in short or "f" in short or long_ & {"--delete", "--force"}):
        return "deleting or overwriting a tag"
    elif sub in ("filter-branch", "filter-repo"):
        return "rewriting history"
    elif sub == "reflog" and plain[:1] and plain[0].lower() in ("expire", "delete"):
        return "deleting the reflog"
    elif sub in ("gc", "prune"):
        return "deleting history objects"
    elif sub == "update-ref":
        return "editing refs by hand"
    elif sub == "clean" and not ("n" in short or "--dry-run" in long_):
        return "clean deletes unsaved files"
    elif sub == "stash" and plain[:1] and plain[0].lower() in ("drop", "clear"):
        return "deleting stashed work"
    elif sub == "checkout" and ("f" in short or "--force" in long_ or any(a in (".", "*", ":/") for a in plain)):
        return "checkout wipes unsaved work"
    elif sub == "restore" and any(a in (".", "*", ":/") for a in plain) and not ({"--staged", "-S"} & set(args) and not
                                                                                     {"--worktree", "-W"} & set(args)):
        return "restore wipes unsaved work"
    elif sub == "switch" and ("f" in short or long_ & {"--discard-changes", "--force"}):
        return "switch wipes unsaved work"
    return None


def _is_git_dir(p: str) -> bool:
    p = p.strip().strip("'\"").replace("\\", "/").rstrip("/")
    return p == ".git" or p.endswith("/.git")


_SCRIPT_DEL_GIT = re.compile(r"(rmtree|remove|unlink|rmdir|Remove-Item|\bri\b|\brm\b|\bdel\b)[^\n]{0,200}?(?<![\w.])\.git(?![\w])", _F)


# ---------- the owner's confirmation ----------
_SYS_DIRS = re.compile(r"^([a-z]:)?[\\/]?(windows|program files( \(x86\))?|programdata)([\\/]|$)|\$env:(systemroot|windir|programfiles|programdata)", _F)
_HOME = re.compile(r"^(~|\$home|\$env:userprofile|%userprofile%)([\\/]|$)", _F)


def _abs(p: str) -> bool:
    return bool(re.match(r"^([a-z]:)?[\\/]", p, _F) or _HOME.match(p))


def _inside(p: str, cwd: str | None) -> bool:
    if not cwd or _HOME.match(p):
        return False
    try:
        a, b = os.path.normcase(os.path.abspath(p)), os.path.normcase(os.path.abspath(cwd))
    except (ValueError, OSError):
        return False
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def _recursive_delete(seg: _Seg, cwd: str | None) -> str | None:
    n, w = seg.name, seg.words[1:]
    opts = [a.lower() for a in w if a.startswith("-") or a.startswith("/")]
    rec = (n == "rm" and any(re.match(r"^-[a-z]*r", o, _F) or o == "--recursive" for o in opts)) or \
          (n in ("remove-item", "ri") and any(o.startswith("-r") for o in opts)) or \
          (n in ("rd", "rmdir", "del", "erase") and any(o in ("/s", "-s") for o in opts))
    if not rec and n not in ("rd", "rmdir"):
        return None
    targets = [a for a in w if not (a.startswith("-") or re.match(r"^/[a-z]$", a, _F))]
    for t in targets:
        tt = t.strip().rstrip("\\/") or "/"
        if tt in ("/", "~", "*", "/*") or re.match(r"^[a-z]:$", tt, _F) or _HOME.match(t) and len(_HOME.sub("", t).strip("\\/")) == 0:
            return "deleting a drive root or the home folder"
        if _SYS_DIRS.search(t):
            return "deleting in system folders"
        if rec and ((_abs(t) and not _inside(t, cwd)) or t.startswith("..")):
            return "deleting a folder outside the project"
    return None


_GUARD_PATH = re.compile(r"TaskFlowGuard|[\\/]backups([\\/\s]|$)", _F)
_MODIFY = {"rm", "del", "erase", "rd", "rmdir", "remove-item", "ri", "move-item", "mv", "mi", "rename-item", "ren", "rni",
           "clear-content", "set-content", "out-file", "add-content", "icacls", "takeown", "copy-item", "cp", "copy", "robocopy"}

SYSTEM_RULES: list[tuple[set[str], re.Pattern | None, str]] = [
    ({"format", "format.com"}, re.compile(r"\b[a-z]:", _F), "formatting a drive"),
    ({"diskpart", "bcdedit"}, None, "low-level work with disks and boot"),
    ({"cipher"}, re.compile(r"/w", _F), "wiping a drive"),
    ({"reg"}, re.compile(r"^\s*\S+\s+(delete|add|import)\b.*\bHK(LM|CR|EY_LOCAL_MACHINE|EY_CLASSES_ROOT)", _F), "editing the system registry"),
    ({"remove-itemproperty", "set-itemproperty", "new-itemproperty", "remove-item", "ri"}, re.compile(r"\bHK(LM|CR):", _F), "editing the system registry"),
    ({"shutdown", "stop-computer", "restart-computer"}, None, "shutting down or restarting the computer"),
    ({"set-executionpolicy", "takeown"}, None, "changing system policies or owners"),
    ({"net"}, re.compile(r"\b(user|localgroup)\b.*/(add|delete)", _F), "Windows user accounts"),
    ({"sc"}, re.compile(r"^\s*\S+\s+(\\\\\S+\s+)?(delete|stop|config)\b", _F), "system services"),
    ({"stop-service", "remove-service", "set-service"}, None, "system services"),
    ({"schtasks"}, re.compile(r"/(delete|change|end)\b", _F), "Task Scheduler tasks"),
    ({"unregister-scheduledtask", "disable-scheduledtask", "stop-scheduledtask"}, None, "Task Scheduler tasks"),
    ({"taskkill", "stop-process", "kill"}, re.compile(r"tfguard|TaskFlowGuard", _F), "stopping the backup guard"),
    ({"start-process", "saps", "start"}, re.compile(r"-Verb\s+RunAs", _F), "running as administrator"),
    ({"runas"}, None, "running as administrator"),
    ({"dropdb", "pg_resetwal"}, None, "deleting a database"),
    ({"alembic"}, re.compile(r"\bdowngrade\b", _F), "an irreversible migration"),
    ({"twine"}, re.compile(r"\bupload\b", _F), "publishing outside"),
    ({"npm", "pnpm", "yarn"}, re.compile(r"\bpublish\b", _F), "publishing outside"),
    ({"gh"}, re.compile(r"\brelease\s+create\b", _F), "publishing outside"),
    ({"docker"}, re.compile(r"\bpush\b", _F), "publishing outside"),
    ({"send-mailmessage", "sendmail", "mail", "mailx"}, None, "sending email"),
]

TEXT_RULES = [(re.compile(p, _F), why) for p, why in [
    (r"\bDROP\s+(DATABASE|TABLE|SCHEMA)\b", "dropping a database or table"),
    (r"\bTRUNCATE\s+(TABLE\s+)?\w+", "truncating a table"),
    (r"\bDELETE\s+FROM\s+[\w.\"`\[\]]+\s*(;|\"|'|\)|$|WHERE\s+(1\s*=\s*1|true)\b)", "deleting all rows of a table"),
    (r"\bmanage\.py\s+flush\b|\bflush\s+--no-?input\b|\bmigrate\s+\S+\s+zero\b", "an irreversible database wipe or migration"),
    (r"api\.telegram\.org/bot[^/\s]*/(send|forward|copy)\w*", "sending a Telegram message"),
    (r"\bsmtplib\b|\bSend-MailMessage\b", "sending email"),
    (r"\b(sk_live_|rk_live_|pk_live_)", "live payment keys"),
    (r"\b(stripe|paypal|yookassa|cloudpayments)\b.*\b(charges?|payments?|payouts?|refunds?|transfers?)\b.*"
     r"(\bcreate\b|\bcapture\b|-X\s*POST\b|(^|\s)-d\s|--data\b)", "a payment operation"),
]]
_DB_FILE = re.compile(r"\.(db|sqlite3?|dump)$", _F)
_WRITE_CALL = re.compile(r"open\([^)]*['\"][wa]|write_text|write_bytes|\.unlink\(|os\.remove|os\.rename|\.replace\(|shutil\.(copy|move|rmtree)|"
                         r"Set-Content|Out-File|Add-Content|Copy-Item|Move-Item|Remove-Item|writeFileSync|fs\.write", _F)


def _protected_write(seg: _Seg, bodies: str) -> bool:
    """A shell way to rewrite a guard file: redirection, sed -i, tee, copy/move/delete onto it, a script that writes it."""
    raw = seg.raw
    if not PROTECTED_FILES.search(raw + "\n" + bodies):
        return False
    if re.search(r">{1,2}\s*['\"]?[^\s'\";|&]*" + PROTECTED_FILES.pattern, raw, _F):
        return True
    n, args = seg.name, seg.words[1:]
    targets = [a for a in args if PROTECTED_FILES.search(a)]
    if n in ("sed", "perl") and any(re.match(r"^-[a-z]*i", a, _F) or a.startswith("--in-place") for a in args) and targets:
        return True
    if n in ("tee", "set-content", "out-file", "add-content", "clear-content", "mv", "move", "move-item", "mi", "ren",
             "rename-item", "rni", "rm", "del", "erase", "remove-item", "ri", "truncate", "dd") and targets:
        return True
    if n in ("cp", "copy", "copy-item", "ci", "robocopy", "xcopy", "install") and args and PROTECTED_FILES.search(args[-1]):
        return True
    if n in INTERPRETERS | SHELLS and _WRITE_CALL.search(raw + "\n" + bodies) and PROTECTED_FILES.search(raw + "\n" + bodies):
        return True
    return False


def _inner(seg: _Seg) -> list[str]:
    """Commands hidden in quotes: `bash -c "…"`, `cmd /c "…"`, `powershell -Command "…"`, `python -c "…os.system('…')"`."""
    if seg.name in SHELLS:
        return seg.quoted
    if seg.name in INTERPRETERS:
        code = [q for q in seg.quoted if re.search(r"\bgit\b|\brm\b|Remove-Item|rmtree", q)]
        return code + [m[1:-1] for q in code for m in _QUOTED.findall(q)]
    return []


def _check(cmd: str, cwd: str | None, depth: int) -> tuple[str, str] | None:
    text, bodies = _heredocs((cmd or "").replace("\r\n", "\n"))
    text = _PS_HERE.sub(" ", text)
    file_bodies = "\n".join(b for head, b in bodies if not re.search(r"\b(cat|tee)\b|>\s*\S", head))   # bodies that run
    all_bodies = "\n".join(b for _, b in bodies)
    segs = _segments(text)
    asks: list[str] = []
    for seg in segs:
        n = seg.name
        if n == "git":
            why = _git(seg)
            if why:
                return "deny", why
        if n in DEL_CMDS and any(_is_git_dir(a) for a in seg.words[1:] if not a.startswith("-")):
            return "deny", "deleting the .git folder"
        if (n in INTERPRETERS | SHELLS) and _SCRIPT_DEL_GIT.search(seg.raw + "\n" + file_bodies):
            return "deny", "deleting the .git folder from a script"
        if depth < 2:
            for inner in _inner(seg):
                hit = _check(inner, cwd, depth + 1)
                if hit and hit[0] == "deny":
                    return hit
                if hit:
                    asks.append(hit[1])
        why = _recursive_delete(seg, cwd)
        if why:
            asks.append(why)
        for names, rx, why in SYSTEM_RULES:
            if n in names and (rx is None or rx.search(seg.raw)):
                asks.append(why)
        if n in _MODIFY and _GUARD_PATH.search(seg.raw):
            asks.append("changing the backup guard or the backups folder" if "taskflowguard" in seg.raw.lower() else "changing or deleting in the backups folder")
        if n in ("sc", "schtasks", "unregister-scheduledtask", "disable-scheduledtask") and re.search(r"TaskFlowGuard", seg.raw, _F):
            asks.append("the action touches the backup guard")
        if re.search(r">{1,2}\s*['\"]?[^\s'\";|&]*TaskFlowGuard", seg.raw, _F):
            asks.append("writing into the backup guard folder")
        if n in DEL_CMDS and any(_DB_FILE.search(a.strip("'\"")) for a in seg.words[1:] if not a.startswith("-")):
            asks.append("deleting a database file or dump")
        # data, people, money: in what the command itself runs; text written by git/echo/cat stays text
        look = seg.bare if n in TEXT_CMDS else seg.raw
        for rx, why in TEXT_RULES:
            if rx.search(look):
                asks.append(why)
        if _protected_write(seg, all_bodies):
            asks.append("overwriting a protection file of the plugin")
    if file_bodies:
        for rx, why in TEXT_RULES:
            if rx.search(file_bodies):
                asks.append(why)
    return ("ask", asks[0]) if asks else None


def check_command(cmd: str, cwd: str | None = None) -> tuple[str, str] | None:
    """('deny'|'ask', reason) for a shell command, or None when it may run."""
    try:
        return _check(cmd or "", cwd, 0)
    except Exception:                                    # a parser bug must not open the gate: fall back to plain words
        t = " ".join((cmd or "").split())
        if re.search(r"\bgit\s+(push\s+.*(--force|-f\b)|reset\s+--hard|rebase|filter-branch|clean\s+-\w*f)", t, _F):
            return "deny", "a dangerous git command"
        return None


def check_file(path: str) -> tuple[str, str] | None:
    if path and PROTECTED_FILES.search(path):
        return "ask", "a file of the security core or history protection"
    return None
