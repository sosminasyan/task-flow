import os
import sqlite3

import pytest

from conftest import make_junction, manifest_of, tree, write
from tfguard.snapshot import list_manifests, take_snapshot


def _basic_files(proj):
    write(proj / "README.md", "# Hello\n")
    write(proj / "src" / "main.py", "print(1)\n" * 50)
    write(proj / "données" / "fichier-ü.txt", "ünïcödé")
    write(proj / "empty.txt", b"")
    write(proj / "bin" / "blob.bin", os.urandom(50_000))


def test_snapshot_restore_roundtrip(env):
    _basic_files(env.proj)
    os.utime(env.proj / "README.md", ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    g = env.make()
    env.register(g)
    res = env.snap(g, "manual")
    assert res["created"] and res["manifest"]["complete"]
    bd = g.load_projects()["proj000001"]["backup_dir"]
    assert os.path.basename(bd) == "Test Project backups"
    for name in ("RECOVERY.md", "restore.py", "project.json"):
        assert os.path.isfile(os.path.join(bd, name))
    r = env.restore(bd, "verify", "--snapshot", "all")
    assert r.returncode == 0, r.stdout + r.stderr
    out = env.tmp / "out"
    r = env.restore(bd, "restore", "--snapshot", "latest", "--to", str(out))
    assert r.returncode == 0, r.stdout + r.stderr
    assert tree(out) == tree(env.proj)
    assert os.stat(out / "README.md").st_mtime_ns == 1_600_000_000_000_000_000
    # destination must be empty
    r = env.restore(bd, "restore", "--snapshot", "latest", "--to", str(out))
    assert r.returncode != 0
    # --only
    out2 = env.tmp / "out2"
    r = env.restore(bd, "restore", "--snapshot", "latest", "--to", str(out2), "--only", "src")
    assert r.returncode == 0
    assert set(tree(out2)) == {"src/main.py"}


def test_restore_verify_detects_corruption(env):
    _basic_files(env.proj)
    g = env.make()
    env.register(g)
    m = env.snap(g)["manifest"]
    bd = g.load_projects()["proj000001"]["backup_dir"]
    h = m["files"]["README.md"]["sha256"]
    p = os.path.join(bd, "objects", h[:2], h)
    with open(p, "wb") as f:
        f.write(b"garbage")
    r = env.restore(bd, "verify")
    assert r.returncode == 1


def test_incremental(env):
    _basic_files(env.proj)
    g = env.make()
    env.register(g)
    first = env.snap(g)
    assert first["created"]
    bd = g.load_projects()["proj000001"]["backup_dir"]
    second = env.snap(g)
    assert second["created"] is False
    assert len(list_manifests(bd)) == 1
    write(env.proj / "src" / "main.py", "print(2)\n")
    third = env.snap(g)
    assert third["created"]
    assert third["manifest"]["stats"]["new_objects"] == 1
    assert len(list_manifests(bd)) == 2


def test_incremental_does_not_rehash(env, monkeypatch):
    _basic_files(env.proj)
    g = env.make()
    env.register(g)
    env.snap(g)
    import tfguard.snapshot as snapmod
    calls = []
    orig = snapmod._process_file
    monkeypatch.setattr(snapmod, "_process_file", lambda *a, **k: calls.append(a[0]) or orig(*a, **k))
    write(env.proj / "new.txt", "x")
    env.snap(g)
    assert [os.path.basename(c) for c in calls] == ["new.txt"]


def test_big_files_chunked(env):
    data = os.urandom(1_000_000) + b"\0" * 300_000
    write(env.proj / "big.bin", data)
    g = env.make(chunk_threshold=400_000, chunk_size=128 * 1024)
    env.register(g)
    m = env.snap(g)["manifest"]
    e = m["files"]["big.bin"]
    assert len(e["chunks"]) == -(-len(data) // (128 * 1024))
    assert e["size"] == len(data)
    bd = g.load_projects()["proj000001"]["backup_dir"]
    out = env.tmp / "out"
    assert env.restore(bd, "restore", "--snapshot", "latest", "--to", str(out)).returncode == 0
    assert (out / "big.bin").read_bytes() == data


def test_sqlite_consistent_copy(env):
    db = env.proj / "app.sqlite3"
    con = sqlite3.connect(db)
    con.execute("pragma journal_mode=wal")
    con.execute("pragma wal_autocheckpoint=0")
    con.execute("create table t(x)")
    con.executemany("insert into t values (?)", [(i,) for i in range(500)])
    con.commit()
    try:
        assert (env.proj / "app.sqlite3-wal").exists()
        g = env.make()
        env.register(g)
        m = env.snap(g)["manifest"]
        assert m["files"]["app.sqlite3"].get("sqlite") is True
        assert not any(k.startswith("app.sqlite3-") for k in m["files"])
        assert m["complete"]
        # a commit that only touches the WAL is still noticed
        con.execute("insert into t values (999)")
        con.commit()
        m2 = env.snap(g)["manifest"]
        assert m2["id"] != m["id"]
    finally:
        con.close()
    bd = g.load_projects()["proj000001"]["backup_dir"]
    out = env.tmp / "out"
    assert env.restore(bd, "restore", "--snapshot", "latest", "--to", str(out)).returncode == 0
    c2 = sqlite3.connect(out / "app.sqlite3")
    assert c2.execute("select count(*) from t").fetchone()[0] == 501
    c2.close()


def test_exclusions_and_data_only_nightly(env):
    p = env.proj
    write(p / "keep.py", "x")
    for rel in ("node_modules/a.js", "sub/node_modules/b.js", ".venv/x", "venv/y", "__pycache__/m.pyc",
                "x.pyc", "a.tmp", "Thumbs.db", ".project/tf.db", ".project/tf.db-wal", "dist/o.js", "build/o",
                ".next/o", "target/o", ".pytest_cache/x", ".mypy_cache/x", ".ruff_cache/x", "logs/app.log",
                "app.log", ".git/config"):
        write(p / rel, "excluded")
    write(p / ".project" / "state.json", "{}")
    write(p / "data" / "big.dat", "DATA")
    write(p / "db.sqlite3.bak", "data-file")
    g = env.make()
    env.register(g, exclude=["*.log"], data=["data", "db.sqlite3.bak"])
    m = env.snap(g, "auto")["manifest"]
    assert set(m["files"]) == {"keep.py", ".project/state.json"}
    m2 = env.snap(g, "nightly")["manifest"]
    assert set(m2["files"]) == {"keep.py", ".project/state.json", "data/big.dat", "db.sqlite3.bak"}
    assert m2["data"] == ["data", "db.sqlite3.bak"]


def test_reparse_points_not_followed(env):
    outside = env.tmp / "outside"
    write(outside / "secret.txt", "secret")
    write(env.proj / "a.txt", "a")
    if not make_junction(env.proj / "link", outside):
        pytest.skip("cannot create junction")
    sym_ok = True
    try:
        os.symlink(outside / "secret.txt", env.proj / "filelink.txt")
    except OSError:
        sym_ok = False
    g = env.make()
    env.register(g)
    m = env.snap(g)["manifest"]
    assert "link" in m["skipped_links"]
    assert not any("secret" in k for k in m["files"])
    if sym_ok:
        assert "filelink.txt" in m["skipped_links"]
    assert set(m["files"]) == {"a.txt"}


def test_interrupted_snapshot_invisible(env):
    for i in range(5):
        write(env.proj / f"f{i}.txt", f"content {i}")
    g = env.make()
    project = env.register(g)
    bd = g.ensure_backup_dir(project)

    def boom(rel, n=[0]):
        n[0] += 1
        if n[0] == 3:
            raise KeyboardInterrupt("simulated crash")

    with pytest.raises(KeyboardInterrupt):
        take_snapshot(bd, project, "auto", g.cfg, now=g.now(), on_file=boom)
    assert list_manifests(bd) == []
    assert os.listdir(os.path.join(bd, "objects"))  # some objects were written
    res = env.snap(g)
    assert res["created"]
    assert len(res["manifest"]["files"]) == 5
    out = env.tmp / "out"
    assert env.restore(bd, "restore", "--snapshot", "latest", "--to", str(out)).returncode == 0
    assert tree(out) == tree(env.proj)


def test_unreadable_file_marks_incomplete_and_alerts(env, monkeypatch):
    write(env.proj / "ok.txt", "ok")
    write(env.proj / "locked.txt", "locked")
    import tfguard.snapshot as snapmod
    orig = snapmod.safe_open_read

    def fake(path, root_real=None):
        if path.endswith("locked.txt"):
            raise PermissionError(32, "sharing violation", path)
        return orig(path, root_real)

    monkeypatch.setattr(snapmod, "safe_open_read", fake)
    g = env.make()
    env.register(g)
    m = env.snap(g)["manifest"]
    assert m["complete"] is False
    assert m["errors"][0]["path"] == "locked.txt"
    assert not (env.home / "alerts" / "file-unreadable@proj000001.json").exists()
    write(env.proj / "ok.txt", "ok2")
    env.snap(g)
    write(env.proj / "ok.txt", "ok3")
    env.snap(g)
    assert (env.home / "alerts" / "file-unreadable@proj000001.json").exists()
