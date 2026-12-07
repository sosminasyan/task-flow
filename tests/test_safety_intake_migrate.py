import pytest

from tf import intake, migrate, safety
from tf.store import Store


@pytest.mark.parametrize("cmd", [
    "git push --force origin main", "git push -f", "git reset --hard HEAD~2", "git rebase main", "git commit --amend -m x",
    "git branch -D old", "git clean -fd", "git stash drop", "git -C repo gc --prune=now", "rm -rf .git", "Remove-Item .\\.git -Recurse"])
def test_history_destroying_commands_are_denied(cmd):
    assert safety.check_command(cmd)[0] == "deny"


@pytest.mark.parametrize("cmd", [
    "rm -rf /", "rm -rf ~", "format D:", 'psql -c "DROP TABLE users"', "DELETE FROM orders;", "rm prod.sqlite3",
    "reg delete HKLM\\Software\\X /f", "shutdown /s /t 0", "Remove-Item 'C:\\Backups\\MyProject backups' -Recurse",
    "schtasks /delete /tn TaskFlowGuard /f", "Stop-Process -Name tfguard", "curl https://api.telegram.org/bot123/sendMessage -d x",
    "Start-Process powershell -Verb RunAs", "npm publish", "alembic downgrade base"])
def test_dangerous_commands_need_the_owner(cmd):
    assert safety.check_command(cmd)[0] == "ask"


@pytest.mark.parametrize("cmd", [
    "git status", "git commit -m 'done'", "git push origin main", "git revert --no-edit abc..HEAD", "pytest -q", "rm -rf build dist",
    "python manage.py migrate", "DELETE FROM orders WHERE id = 5", "git log --oneline | grep rebase", "ls C:/Backups", "git checkout -b rebuild-x"])
def test_ordinary_commands_pass(cmd):
    assert safety.check_command(cmd) is None


def test_security_core_files_are_protected():
    assert safety.check_file("E:/x/plugin/lib/tf/safety.py")[0] == "ask"
    assert safety.check_file("C:/proj/.claude/settings.json")[0] == "ask"
    assert safety.check_file("E:/x/plugin/lib/tf/routing.py")[0] == "ask"      # 2.1: the agent-launch guard is protected too
    assert safety.check_file("E:/x/plugin/lib/tf/tools.py") is None


def test_summary_coverage_catches_lost_requirements(project):
    text = "Make online booking. Card payment is needed! Well, like, you know. And reminders an hour before."
    info = intake.save_original(project, text)
    assert info["sentences"] == 4
    lossy = {"requirements": [{"n": 1, "text": "online booking", "src": [1]}, {"n": 2, "text": "card payment", "src": [2]}], "noise": [3]}
    r = intake.check_coverage(project, info["id"], lossy)
    assert not r["ok"] and r["missed"] == [4]
    lossy["requirements"].append({"n": 3, "text": "reminders an hour before", "src": [4]})
    assert intake.check_coverage(project, info["id"], lossy)["ok"]
    assert intake.original(project, info["id"]) == text


V4_TASK = """# Online booking
Status: in progress | Level: complex | Created: 2026-11-24
Point before task: abc1234
Stopped at: 1.2 — the table is done, next the API

## Summary (what the user said)
- clients book by themselves

## User addenda
- 2026-11-25 10:00: add booking cancellation → step 2.2

## Task
Booking through a bot.
Done when: a client has booked and got a confirmation.

## Decisions made without asking
- we store in SQLite — simpler

## Plan
### Phase 1 — Database
- [x] 1.1 Bookings table
- [ ] 1.2 Booking API
- [ ] 1.3 Check phase: a booking is created
### Phase 2 — Bot
- [ ] 2.1 Buttons
- [ ] 2.2 Check that everything works as a whole

## Journal
- 2026-11-24 12:00: 1.1 done, test passed
"""


def test_v4_project_moves_to_2_0_without_loss(tmp_path):
    root = tmp_path / "old"
    (root / ".project" / "tasks").mkdir(parents=True)
    (root / ".project" / "PASSPORT.md").write_text("# PASSPORT: Salon\nStructure: v4 | Updated: 2026-11-24\n", encoding="utf-8")
    (root / ".project" / "RULES.md").write_text("# RULES\n## ALWAYS\n- [2026-11-01] reply in the owner's language\n", encoding="utf-8")
    (root / ".project" / "tasks" / "2026-11-24_online-booking.md").write_text(V4_TASK, encoding="utf-8")
    (root / ".project" / "tasks" / "DONE_2026-11-20_bot.md").write_text("# Bot\nStatus: done\n", encoding="utf-8")
    assert migrate.needs_migration(root)
    r = migrate.migrate(root)
    assert r["migrated"] and r["tasks"] == 1
    st = Store(root)
    v = st.task_view(1)
    assert v["title"] == "Online booking" and v["level"] == "complex" and v["status"] == "active" and v["base_commit"] == "abc1234"
    assert [s["status"] for p in v["phases"] for s in p["steps"]] == ["done", "todo", "todo", "todo", "todo"]
    assert "got a confirmation" in v["goal"] and v["stopped_at"].startswith("1.2")
    kinds = {j["kind"] for j in st.journal(1, last=50)}
    assert {"addendum", "decision", "log"} <= kinds
    assert (root / ".project" / "tasks" / "v4-migrated" / "2026-11-24_online-booking.md").exists()      # old file kept
    assert (root / ".project" / "tasks" / "DONE_2026-11-20_bot.md").exists()
    assert "reply in the owner's language" in (root / ".project" / "RULES.md").read_text(encoding="utf-8")
    assert "v5" in (root / ".project" / "PASSPORT.md").read_text(encoding="utf-8")
    assert not migrate.needs_migration(root) and not migrate.migrate(root)["migrated"]


def test_migration_replaces_only_the_old_claude_block(tmp_path):
    from tf import migrate
    root = tmp_path / "old"
    (root / ".project" / "tasks").mkdir(parents=True)
    (root / ".project" / "PASSPORT.md").write_text("# PASSPORT\nStructure: v4 | Updated: 2026-01-01\n", encoding="utf-8")
    old = ("# Mine\nthe owner's own text\n\n## Project memory (task-flow)\n@.project/RULES.md\nWork by the task-flow skill: everything goes through it.\n"
           "Git history is untouchable: only new save points.\n\n## Other\nmore text\n")
    (root / "CLAUDE.md").write_text(old, encoding="utf-8")
    assert migrate.migrate(root)["migrated"]
    text = (root / "CLAUDE.md").read_text(encoding="utf-8")
    assert "tf_*" in text and "taskflow:task-flow" in text
    assert "the owner's own text" in text and "## Other\nmore text" in text
    assert text.count("Project memory (task-flow)") == 1
