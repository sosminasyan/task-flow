import os

from conftest import write
from tfguard.snapshot import list_manifests


def test_recovery_md_lists_points_and_project_part(env):
    write(env.proj / "a.txt", "1")
    write(env.proj / ".project" / "recovery.md", "Run: `python app.py`. Secrets are in the password manager.")
    g = env.make()
    env.register(g, data=["data"])
    env.snap(g, "manual")
    write(env.proj / "a.txt", "2")
    env.snap(g, "auto")
    bd = g.load_projects()["proj000001"]["backup_dir"]
    text = open(os.path.join(bd, "RECOVERY.md"), encoding="utf-8").read()
    for sid in list_manifests(bd):
        assert sid in text
    assert "manual" in text and "auto" in text
    assert "Run: `python app.py`" in text
    assert "python restore.py restore --snapshot latest --to" in text
    for section in ("## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 6.", "## 7.", "## 8."):
        assert section in text
    assert ".env" in text


def test_recovery_md_without_project_part(env):
    write(env.proj / "a.txt", "1")
    g = env.make()
    env.register(g)
    env.snap(g)
    bd = g.load_projects()["proj000001"]["backup_dir"]
    text = open(os.path.join(bd, "RECOVERY.md"), encoding="utf-8").read()
    assert "The project-specific part is not filled in" in text


def test_foreign_backup_folder_untouched(env):
    foreign = env.backups / "Test Project backups"
    write(foreign / "their.txt", "foreign")
    write(env.proj / "a.txt", "1")
    g = env.make()
    env.register(g)
    env.snap(g)
    bd = g.load_projects()["proj000001"]["backup_dir"]
    assert os.path.basename(bd) == "Test Project (proj000001) backups"
    assert sorted(os.listdir(foreign)) == ["their.txt"]


def test_replica_copy(env):
    rep = env.tmp / "replica"
    rep.mkdir()
    write(env.proj / "a.txt", "1")
    g = env.make(replicas=[str(rep), str(env.tmp / "offline")])
    env.register(g)
    env.snap(g)
    bd = g.load_projects()["proj000001"]["backup_dir"]
    rb = rep / os.path.basename(bd)
    assert (rb / "RECOVERY.md").exists() and (rb / "restore.py").exists()
    assert sorted(os.listdir(rb / "snapshots")) == sorted(os.listdir(os.path.join(bd, "snapshots")))
    out = env.tmp / "out"
    r = env.restore(str(rb), "restore", "--snapshot", "latest", "--to", str(out))
    assert r.returncode == 0 and (out / "a.txt").read_text() == "1"
