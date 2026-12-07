import json

from tf import config, db
from tf.hub import Hub
from tf.usage import Context, Usage, alias, context_tokens, cost_of, parse_transcript


def line(mid, model, i, o, cr=0, cw=0, side=False):
    return json.dumps({"type": "assistant", "isSidechain": side,
                       "message": {"id": mid, "model": model, "usage": {"input_tokens": i, "output_tokens": o,
                                   "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw}}})


def test_cost_weights():
    cfg = config.load()
    assert alias("claude-opus-5-5") == "opus" and alias("claude-haiku-5-5-20260101") == "haiku"
    assert cost_of(cfg, "haiku", t_in=1000) == 1000
    assert cost_of(cfg, "claude-opus-5-5", t_in=1000, t_out=100) == 5 * (1000 + 500)
    assert cost_of(cfg, "nvidia/nemotron-3-super:free", t_in=10**6) == 0     # free model: not our limit


def test_transcript_parse_merges_message_lines_and_resumes(tmp_path):
    f = tmp_path / "s.jsonl"
    f.write_text("\n".join([line("m1", "claude-opus-5-5", 10, 5, cr=1000), line("m1", "claude-opus-5-5", 10, 50, cr=1000),
                            line("m2", "claude-haiku-5-5", 7, 7, side=True), '{"type":"user"}', "broken"]) + "\n", encoding="utf-8")
    rows, off = parse_transcript(f)
    assert len(rows) == 1 and rows[0]["t_out"] == 50
    assert context_tokens(f) == 1010
    with f.open("a", encoding="utf-8") as h:
        h.write(line("m3", "claude-opus-5-5", 1, 1) + "\n" + '{"type":"assist')       # last line still being written
    rows2, off2 = parse_transcript(f, off)
    assert [r["t_in"] for r in rows2] == [1] and off2 > off


def test_weekly_percent_is_calibrated_from_real_samples():
    hub = Hub()
    u = Usage(hub)
    assert u.percent_per_unit() is None
    t = db.now()
    hub.con.execute("INSERT INTO limit_sample VALUES(?,?,?,?)", (t - 3600, "seven_day", 10.0, ""))
    hub.con.execute("INSERT INTO usage(ts,project_id,task_id,role,model,cost) VALUES(?,?,?,?,?,?)", (t - 1800, "p", 1, "executor", "haiku", 1_000_000))
    hub.con.execute("INSERT INTO usage(ts,project_id,task_id,role,model,cost) VALUES(?,?,?,?,?,?)", (t - 1700, "p", 2, "orchestrator", "opus", 3_000_000))
    hub.con.execute("INSERT INTO limit_sample VALUES(?,?,?,?)", (t - 60, "seven_day", 12.0, ""))
    assert abs(u.percent_per_unit() - 2.0 / 4_000_000) < 1e-12
    b = u.breakdown("p")
    assert b["total"]["percent"] == 2.0 and u.task_percent("p", 1) == 0.5
    assert {r["key"]: r["percent"] for r in b["by_role"]} == {"orchestrator": 1.5, "executor": 0.5}
    assert b["limits"]["seven_day"]["percent"] == 12.0 and b["limits"]["seven_day"]["hours_left"]


def test_context_mark_is_fixed_and_only_reminds():
    hub = Hub()
    c = Context(hub)
    hub.touch_session("s-new", "p")
    st = c.state("p", "s-new", 150_000)
    assert st["level"] == "green" and st["threshold"] == 600_000          # 150k is nothing: the plugin alone needs that much
    assert c.state("p", "s-new", 500_000)["level"] == "yellow" and c.state("p", "s-new", 610_000)["level"] == "red"
    first = c.sample("p", "s-new", 610_000)
    assert first["level"] == "red" and first["changed"] and first["remind"]
    again = c.sample("p", "s-new", 620_000)
    assert not again["changed"] and not again["remind"]                   # reminded once, not on every step
    hub.put("ctx_remind:s-new", db.now() - 46 * 60)
    assert c.sample("p", "s-new", 630_000)["remind"]                      # and again after a while

