import json
import os
import subprocess

import pytest

from conftest import write
from tfguard import gitmirror

GIT = gitmirror.find_git()
pytestmark = pytest.mark.skipif(not GIT, reason="git not installed")
GC = ["-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "init.defaultBranch=main",
      "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"]


def git(cwd, *args):
    r = subprocess.run([GIT, *GC, *args], cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def mirror_refs(mirror):
    out = subprocess.run([GIT, "--git-dir", mirror, "for-each-ref", "--format=%(objectname) %(refname)"],
                         capture_output=True, text=True).stdout
    return {line.split(" ", 1)[1]: line.split(" ", 1)[0] for line in out.splitlines() if line}


def test_git_mirror_fetch_keep_deleted_and_rewritten(env):
    p = env.proj
    git(p, "init", "-q")
    write(p / "a.txt", "1")
    git(p, "add", "-A")
    git(p, "commit", "-q", "-m", "A")
    git(p, "tag", "v1")
    g = env.make()
    env.register(g)
    m = env.snap(g)["manifest"]
    bd = g.load_projects()["proj000001"]["backup_dir"]
    mirror = os.path.join(bd, "git-mirror.git")
    head_a = git(p, "rev-parse", "HEAD")
    assert m["git"] == {"head": head_a, "mirror": "ok"}
    refs = mirror_refs(mirror)
    assert refs["refs/heads/main"] == head_a and "refs/tags/v1" in refs
    cfg = subprocess.run([GIT, "--git-dir", mirror, "config", "--get", "receive.denyNonFastForwards"],
                         capture_output=True, text=True).stdout.strip()
    assert cfg == "true"

    # new branch, then delete it in the project: mirror keeps it
    git(p, "checkout", "-q", "-b", "feature")
    write(p / "b.txt", "2")
    git(p, "add", "-A")
    git(p, "commit", "-q", "-m", "B")
    env.snap(g)
    feature = git(p, "rev-parse", "HEAD")
    git(p, "checkout", "-q", "main")
    git(p, "branch", "-q", "-D", "feature")
    write(p / "a.txt", "3")
    git(p, "commit", "-q", "-am", "C")
    env.snap(g)
    head_c = git(p, "rev-parse", "HEAD")
    refs = mirror_refs(mirror)
    assert refs["refs/heads/feature"] == feature
    assert refs["refs/heads/main"] == head_c

    # rewrite history: old main stays, new tip goes to refs/rewritten/<ts>/main + alert
    git(p, "commit", "-q", "--amend", "-m", "C rewritten")
    res = env.snap(g)
    new_tip = git(p, "rev-parse", "HEAD")
    refs = mirror_refs(mirror)
    assert refs["refs/heads/main"] == head_c
    rw = {k: v for k, v in refs.items() if k.startswith("refs/rewritten/")}
    assert list(rw.values()) == [new_tip] and list(rw)[0].endswith("/main")
    assert res["manifest"]["git"]["head"] == new_tip
    alert = json.loads((env.home / "alerts" / "history-rewritten@proj000001.json").read_text(encoding="utf-8"))
    assert alert["resolved"] is False and alert["count"] == 1
    assert not any(k.startswith("refs/tfguard-staging") for k in refs)

    # continuing on top of the rewritten history fast-forwards the same rewritten ref, no new alert
    write(p / "a.txt", "4")
    git(p, "commit", "-q", "-am", "D")
    env.snap(g)
    refs = mirror_refs(mirror)
    rw = {k: v for k, v in refs.items() if k.startswith("refs/rewritten/")}
    assert list(rw.values()) == [git(p, "rev-parse", "HEAD")]
    alert = json.loads((env.home / "alerts" / "history-rewritten@proj000001.json").read_text(encoding="utf-8"))
    assert alert["count"] == 1

    # the mirror can be cloned
    clone = env.tmp / "clone"
    subprocess.run([GIT, "clone", "-q", mirror, str(clone)], check=True, capture_output=True)
    assert (clone / "a.txt").exists()


def test_no_git_alert(env):
    (env.proj / ".git").mkdir()
    write(env.proj / "x.txt", "x")
    g = env.make()
    g.git = None
    env.register(g)
    m = env.snap(g)["manifest"]
    assert m["git"]["mirror"] == "none"
    assert (env.home / "alerts" / "no-git@proj000001.json").exists()
