import json
import os

import pytest

from conftest import SID, make_junction, write
from tfguard import reqcheck
from tfguard.reqcheck import CheckContext, RequestError, validate
from tfguard.util import norm
from tfguard.winutil import SID_ADMINS

ALICE, BOB = "S-1-5-21-1-1-1-1001", "S-1-5-21-1-1-1-1002"


@pytest.fixture
def ctx(tmp_path):
    users = tmp_path / "Users"
    (users / "alice" / "proj").mkdir(parents=True)
    (users / "bob" / "proj").mkdir(parents=True)
    (tmp_path / "forbidden" / "inner").mkdir(parents=True)
    (tmp_path / "work" / "alice_proj").mkdir(parents=True)
    (tmp_path / "work" / "bob_proj").mkdir(parents=True)
    (tmp_path / "work" / "admin_proj").mkdir(parents=True)
    (tmp_path / "work" / "container" / "forbidden2").mkdir(parents=True)
    write(tmp_path / "work" / "file.txt", "x")
    owners = {
        norm(users / "alice"): ALICE, norm(users / "bob"): BOB,
        norm(tmp_path / "work" / "bob_proj"): BOB, norm(tmp_path / "work" / "admin_proj"): SID_ADMINS,
        norm(users / "bob" / "proj"): BOB,
    }
    c = CheckContext(owner_of=lambda p: owners.get(norm(p), ALICE),
                     forbidden_roots=[str(tmp_path / "forbidden"), str(tmp_path / "work" / "container" / "forbidden2")],
                     users_root=str(users), projects={})
    c.tmp = tmp_path
    return c


def reg(path, **kw):
    r = {"action": "register", "id": "abc123def", "name": "Proj", "path": str(path)}
    r.update(kw)
    return r


def rejects(req, ctx, sid=ALICE, match=None):
    with pytest.raises(RequestError) as ei:
        validate(req, sid, ctx)
    if match:
        assert match in str(ei.value)
    return str(ei.value)


def test_valid_register(ctx):
    r = validate(reg(ctx.tmp / "work" / "alice_proj", data=["data", "db\\x.sqlite3"], exclude=["*.log"]), ALICE, ctx)
    assert r["path"] == str(ctx.tmp / "work" / "alice_proj")
    assert r["data"] == ["data", "db/x.sqlite3"]
    assert r["interval_min"] == 60
    validate(reg(ctx.tmp / "Users" / "alice" / "proj"), ALICE, ctx)   # own profile is fine


def test_admin_owned_dir_accepted(ctx):
    validate(reg(ctx.tmp / "work" / "admin_proj"), ALICE, ctx)


def test_reject_basic_fields(ctx):
    good = ctx.tmp / "work" / "alice_proj"
    rejects("not a dict", ctx)
    rejects({"action": "delete", "id": "abc123def"}, ctx, match="unknown")
    for bad_id in ("ABC123def", "abc", "a" * 33, "abc-123-def", 123):
        rejects(reg(good, id=bad_id), ctx, match="id")
    for bad_name in ("", "   ", "a/b", "a\\b", "a:b", "a*b", "a?b", 'a"b', "a<b", "a>b", "a|b", "a..b", None):
        rejects(reg(good, name=bad_name), ctx)
    rejects(reg(good, interval_min=0), ctx)
    rejects(reg(good, interval_min="60"), ctx)


def test_reject_paths(ctx):
    t = ctx.tmp
    rejects(reg("relative\\path"), ctx, match="absolute")
    rejects(reg("\\\\server\\share\\x"), ctx, match="absolute")
    rejects(reg(t / "work" / "missing"), ctx, match="does not exist")
    rejects(reg(t / "work" / "file.txt"), ctx, match="is not a directory")
    rejects(reg("C:\\"), ctx, match="drive root")
    rejects(reg(t / "forbidden" / "inner"), ctx, match="forbidden location")
    rejects(reg(t / "work" / "container"), ctx, match="forbidden location")  # contains a forbidden root
    rejects(reg(t / "Users"), ctx)                                           # the profiles root itself
    rejects(reg(t / "Users" / "bob" / "proj"), ctx, match="another user's profile")
    rejects(reg(t / "work" / "bob_proj"), ctx, match="owner")
    rejects(reg(t / "work" / "alice_proj"), ctx, sid=BOB, match="owner")


def test_reject_reparse_path(ctx):
    link = ctx.tmp / "work" / "link"
    if not make_junction(link, ctx.tmp / "work" / "alice_proj"):
        pytest.skip("cannot create junction")
    rejects(reg(link), ctx, match="is a link")
    (ctx.tmp / "work" / "alice_proj" / "sub").mkdir()
    rejects(reg(link / "sub"), ctx, match="link")                             # parent is a junction


def test_reject_data_exclude_escape(ctx):
    good = ctx.tmp / "work" / "alice_proj"
    for bad in (["../x"], ["a/../../x"], ["C:\\x"], ["\\abs"], ["/abs"], ["d:rel"], [""], "notalist"):
        rejects(reg(good, data=bad), ctx)
        rejects(reg(good, exclude=bad), ctx)


def test_reject_foreign_id_and_snapshot_rules(ctx):
    good = ctx.tmp / "work" / "alice_proj"
    ctx.projects = {"abc123def": {"id": "abc123def", "path": str(good), "owner_sid": ALICE}}
    rejects(reg(good), ctx, sid=BOB)
    rejects({"action": "snapshot", "id": "abc123def"}, ctx, sid=BOB, match="another user")
    rejects({"action": "snapshot", "id": "zzz999zzz"}, ctx, match="no project is registered")
    rejects({"action": "snapshot", "id": "abc123def", "kind": "nightly"}, ctx, match="snapshot kind")
    r = validate({"action": "snapshot", "id": "abc123def", "kind": "pre-task", "reason": "before a task"}, ALICE, ctx)
    assert r["kind"] == "pre-task"
    rejects(reg(good, id="other1234"), ctx, match="already registered")


def test_default_forbidden_roots_include_system_dirs(tmp_path):
    roots = reqcheck.default_forbidden_roots(str(tmp_path / "h"), str(tmp_path / "b"))
    n = {norm(r) for r in roots}
    assert norm(os.environ["SystemRoot"]) in n and norm(os.environ["ProgramData"]) in n
    assert norm(tmp_path / "h") in n and norm(tmp_path / "b") in n


def test_process_requests_end_to_end(env):
    g = env.make()
    rq = env.home / "requests"
    (rq / "good.json").write_text(json.dumps({"action": "register", "id": "proj000001", "name": "Projet été",
                                              "path": str(env.proj)}), encoding="utf-8")
    (rq / "bad.json").write_text("{not json", encoding="utf-8")
    (rq / "evil.json").write_text(json.dumps({"action": "register", "id": "proj000002", "name": "E",
                                              "path": os.environ["SystemRoot"]}), encoding="utf-8")
    (rq / "ignored.tmp").write_text("{}", encoding="utf-8")
    g.process_requests()
    assert g.load_projects()["proj000001"]["name"] == "Projet été"
    assert g.load_projects()["proj000001"]["owner_sid"] == SID
    assert sorted(os.listdir(rq)) == ["done", "ignored.tmp", "rejected"]
    rej = os.listdir(rq / "rejected")
    assert len([n for n in rej if n.endswith(".reason.json")]) == 2
    reasons = [json.loads((rq / "rejected" / n).read_text(encoding="utf-8"))["reason"]
               for n in rej if n.endswith(".reason.json")]
    assert any("JSON" in r for r in reasons) and any("forbidden location" in r for r in reasons)
    assert len(os.listdir(rq / "done")) == 1
    a = json.loads((env.home / "alerts" / "request-rejected.json").read_text(encoding="utf-8"))
    assert a["count"] == 2 and not a["resolved"]
    # a snapshot request is executed on the next tick
    (rq / "snap.json").write_text(json.dumps({"action": "snapshot", "id": "proj000001", "kind": "pre-task",
                                              "reason": "before a task"}), encoding="utf-8")
    write(env.proj / "a.txt", "a")
    g.tick()
    st = g.load_status("proj000001")
    assert st["last_snapshot"]["kind"] == "pre-task"
    assert (env.home / "status" / "health.json").exists()
