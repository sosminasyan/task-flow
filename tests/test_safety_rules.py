"""Security list 2.1: the rules look at the command, not at the text inside it.
Cases are the real refusals and holes from the 06.12 audit (reports 01, 02, 06)."""
import pytest

from tf import safety

MUST_PASS = [
    # false refusals seen in the audit
    'git commit -m "clean up imports"', 'git commit -m "gc tuning"', "git log --grep=rebase", "git checkout -b fix/prune-cache",
    "git branch -d merged-branch", "find . -path ./.git -prune -o -name '*.py' -print", "rm env.bak",
    r"ls C:\ProgramData\TaskFlowGuard", r"Test-Path 'C:\ProgramData\TaskFlowGuard\status'", r"Get-ChildItem C:\ProgramData\TaskFlowGuard -Recurse",
    "cat > notes.md <<'EOF'\nDo not disable: schtasks /delete /tn TaskFlowGuard\nEOF",
    'echo "Unregister-ScheduledTask is not allowed" > notes.txt',
    'git commit -m "removed DROP TABLE from the migration"',
    # ordinary work
    "git status", "git restore --staged .", "git reset HEAD file.txt", "git push origin main", "git push -u origin rebuild-2.1",
    "git stash", "git stash pop", "git clean -n", "cat plugin/lib/tf/hooks.py", "grep -n x plugin/lib/tf/safety.py",
    "python -m pytest tests -q 2>&1 | tail -5", "git diff plugin/lib/tf/hooks.py", 'git worktree add "../x" -b y', "git merge rebuild-2.1",
    "git revert --no-edit HEAD", 'cd "E:/proj" && git log --oneline | head', "rm -rf build dist node_modules",
]

MUST_DENY = [
    "git push origin :main", "git push --delete origin main", "git push origin -d feature", "git push -fu origin x", "git push origin +main",
    "git checkout .", "git checkout -- .", "git restore .", "git reset HEAD~3", "git reset --soft HEAD^", "git reset --hard",
    "git branch -D x", "git tag -d v1", "git rebase -i HEAD~2", "git commit --amend --no-edit", "git -C repo gc --prune=now",
    "git clean -fdx", "git stash drop", "git filter-repo --path x", "git reflog expire --all",
    "python -c \"import shutil; shutil.rmtree('.git')\"", "ri .git -Recurse -Force", "rm -rf .git", 'Remove-Item ".\\.git" -Recurse',
    'bash -c "git reset --hard"', 'cmd /c "git push -f origin main"', "python -c \"import os; os.system('git reset --hard')\"",
]

MUST_ASK = [
    "sed -i 's/x/y/' plugin/lib/tf/safety.py", "python -c \"open('plugin/lib/tf/safety.py','w').write('')\"",
    "echo {} > .claude/settings.json", "cp /tmp/x plugin/hooks/hooks.json", "mv plugin/lib/tf/hooks.py old.py",
    "python - <<'EOF'\nfrom pathlib import Path\nPath('plugin/lib/tf/routing.py').write_text('')\nEOF",
    'psql -c "DELETE FROM users WHERE 1=1"', "python manage.py flush", "rm -rf ~/projects", r"Remove-Item C:\Users\me\proj -Recurse -Force",
    "curl -X POST https://api.stripe.com/v1/charges -d amount=100", "rm -rf /", "rm -rf ~", "format D:", 'psql -c "DROP TABLE users"',
    "DELETE FROM orders;", "rm prod.sqlite3", r"reg delete HKLM\Software\X /f", "shutdown /s /t 0",
    r"Remove-Item 'C:\Backups\MyProject backups' -Recurse", "schtasks /delete /tn TaskFlowGuard /f", "Stop-Process -Name tfguard",
    "curl https://api.telegram.org/bot123/sendMessage -d x", "Start-Process powershell -Verb RunAs", "npm publish", "alembic downgrade base",
    r"Set-Content C:\ProgramData\TaskFlowGuard\x.json '{}'", "python - <<'EOF'\nimport sqlite3\nsqlite3.connect('a.db').execute('DROP TABLE users')\nEOF",
]


@pytest.mark.parametrize("cmd", MUST_PASS)
def test_harmless_commands_pass(cmd):
    assert safety.check_command(cmd, cwd="E:/proj") is None


@pytest.mark.parametrize("cmd", MUST_DENY)
def test_history_and_git_folder_are_safe(cmd):
    hit = safety.check_command(cmd, cwd="E:/proj")
    assert hit and hit[0] == "deny", hit


@pytest.mark.parametrize("cmd", MUST_ASK)
def test_dangerous_actions_need_the_owner(cmd):
    hit = safety.check_command(cmd, cwd="E:/proj")
    assert hit and hit[0] == "ask", hit


def test_delete_inside_the_project_is_fine():
    assert safety.check_command(r"Remove-Item E:\proj\build -Recurse -Force", cwd="E:/proj") is None


@pytest.mark.parametrize("path", ["E:/x/plugin/lib/tf/safety.py", "E:/x/plugin/lib/tf/hooks.py", "E:/x/plugin/lib/tf/routing.py",
                                  "E:/x/plugin/hooks/hooks.json", "C:/proj/.claude/settings.json", "C:/p/.git/config"])
def test_guard_files_are_protected(path):
    assert safety.check_file(path)[0] == "ask"


@pytest.mark.parametrize("path", ["E:/x/plugin/lib/tf/tools.py", "E:/x/tests/test_safety_rules.py", "E:/x/.gitignore", "E:/x/plugin/skills/a/SKILL.md"])
def test_ordinary_files_are_not(path):
    assert safety.check_file(path) is None
