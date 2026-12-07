import os
import subprocess
import sys
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[1] / "plugin" / "lib"
sys.path.insert(0, str(LIB))


@pytest.fixture(autouse=True)
def tf_home(tmp_path, monkeypatch):
    """Every test gets its own ~/.taskflow and no access to the real backup guard."""
    home = tmp_path / "tfhome"
    monkeypatch.setenv("TASKFLOW_HOME", str(home))
    monkeypatch.setenv("TASKFLOW_NO_DISPATCHER", "1")
    monkeypatch.setenv("TASKFLOW_NO_TOAST", "1")          # real toasts are checked by hand (see the decision log)
    monkeypatch.setenv("TFGUARD_REQUESTS", str(tmp_path / "no-guard" / "requests"))
    monkeypatch.setenv("TFGUARD_STATUS", str(tmp_path / "no-guard" / "status"))
    return home


@pytest.fixture
def project(tmp_path):
    from tf import migrate
    root = tmp_path / "proj"
    migrate.init_project(root, "Test project")
    subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@t"], check=True)
    return root


PLAN = [{"title": "Skeleton", "steps": [
            {"title": "Module a", "complexity": 2, "brief": {"do": "write a.py", "files": ["a.py"], "done_when": "it imports", "check": "python -c \"import a\""}},
            {"title": "Module b", "complexity": 3, "brief": {"do": "write b.py", "files": ["b.py"], "done_when": "it imports", "check": "python -c \"import b\""}},
            {"title": "Check phase: import"}]},
        {"title": "Logic", "steps": [
            {"title": "Payment", "complexity": 5, "risk": True, "kind": "code",
             "brief": {"do": "payment", "files": ["pay.py"], "done_when": "tests", "check": "python -m pytest -q"}},
            {"title": "Check that everything works as a whole"}]}]


def run_hook(event: str, data: dict, env: dict | None = None) -> dict:
    import json
    p = subprocess.run([sys.executable, "-S", "-E", str(LIB / "tf" / "hooks.py"), event], input=json.dumps(data), capture_output=True,
                       text=True, encoding="utf-8", env={**os.environ, **(env or {})})
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout) if p.stdout.strip() else {}
