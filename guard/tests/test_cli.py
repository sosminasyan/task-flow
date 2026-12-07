import json
import os
import subprocess
import sys

from conftest import GUARD_DIR, write


def run_cli(home, *args):
    env = dict(os.environ, TFGUARD_HOME=str(home), PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-m", "tfguard", *args], cwd=str(GUARD_DIR), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def test_selftest_cli(tmp_path):
    r = run_cli(tmp_path / "home", "selftest")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Selftest passed" in r.stdout


def test_status_request_list(env):
    g = env.make()
    write(env.proj / "a.txt", "a")
    env.register(g)
    env.snap(g)
    g.write_health()
    r = run_cli(env.home, "status")
    assert r.returncode == 0 and "Test Project" in r.stdout and "running" in r.stdout
    r = run_cli(env.home, "request", json.dumps({"action": "snapshot", "id": "proj000001"}))
    assert r.returncode == 0
    assert [n for n in os.listdir(env.home / "requests") if n.endswith(".json")]
    r = run_cli(env.home, "list")
    assert "1 snapshot(s)" in r.stdout
    r = run_cli(env.home, "verify", "proj000001")
    assert r.returncode == 0, r.stdout
    r = run_cli(env.home, "remove", "proj000001")
    assert r.returncode == 0 and g.load_projects() == {}
