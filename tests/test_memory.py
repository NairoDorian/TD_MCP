"""Tests for td_mcp.memory (SQLite-backed session memory recall + trust tiers)."""

import sqlite3

from td_mcp.memory import SessionMemory, TIERS


def test_save_and_recall(tmp_path):
    m = SessionMemory(str(tmp_path / "session.db"))
    m.save("user", "create a feedback TOP network")
    m.save("agent", "wired Noise into Feedback")
    m.save("user", "now add an audio reactive chain")
    hits = m.recall("feedback network")
    assert len(hits) >= 1
    assert any("feedback" in h["text"].lower() for h in hits)
    assert "trust_tier" in hits[0]


def test_persists_across_instances(tmp_path):
    p = str(tmp_path / "session.db")
    SessionMemory(p).save("user", "remember the LED wall mapping")
    m2 = SessionMemory(p)
    assert len(m2) == 1
    assert "LED wall" in m2.recall("LED")[0]["text"]


def test_summarize(tmp_path):
    m = SessionMemory(str(tmp_path / "session.db"))
    m.save("user", "step one")
    m.save("agent", "step two")
    assert "step one" in m.summarize()


def test_trust_tier_ranking(tmp_path):
    """Higher-trust (bundled) hits rank before lower-trust (community) ones."""
    m = SessionMemory(str(tmp_path / "t.db"))
    m.save("learned", "noise top drives a level chop chain", trust_tier="bundled")
    m.save("learned", "noise top is great for organic motion", trust_tier="community")
    hits = m.recall("noise top chain")
    # Both match, but the bundled (trusted) entry should come first.
    assert len(hits) == 2
    assert hits[0]["trust_tier"] == "bundled"
    assert hits[1]["trust_tier"] == "community"


def test_trust_tier_invalid_defaults(tmp_path):
    m = SessionMemory(str(tmp_path / "b.db"))
    e = m.save("user", "hello", trust_tier="bogus")
    assert e["trust_tier"] == "personal"


def test_recall_empty_query(tmp_path):
    m = SessionMemory(str(tmp_path / "e.db"))
    m.save("user", "something about colors")
    assert m.recall("   ") == []


def test_clear(tmp_path):
    m = SessionMemory(str(tmp_path / "c.db"))
    m.save("user", "a")
    m.save("user", "b")
    assert len(m) == 2
    m.clear()
    assert len(m) == 0


def test_uses_sqlite(tmp_path):
    p = str(tmp_path / "s.db")
    m = SessionMemory(p)
    m.save("user", "persistence test")
    m.close()
    # The store is a real SQLite database.
    conn = sqlite3.connect(p)
    count = conn.execute("SELECT count(*) FROM memory").fetchone()[0]
    assert count == 1
    conn.close()


def test_tiers_constant():
    assert TIERS == ("official", "bundled", "personal", "community", "experimental")


def test_stemmed_recall_kept(tmp_path):
    """Porter-stemmed FTS5 hits (e.g. 'shader' -> 'shaders') are NOT dropped."""
    m = SessionMemory(str(tmp_path / "stem.db"))
    m.save("learned", "compile glsl shaders inside touchdesigner")
    hits = m.recall("shader")
    assert len(hits) == 1
    assert "shaders" in hits[0]["text"]
    m.close()


def test_tag_only_recall(tmp_path):
    """Tags are indexed in FTS5 so tag-only queries still match."""
    m = SessionMemory(str(tmp_path / "tags.db"))
    m.save("note", "keep gamma at 2.2", tags=["colormanagement", "aces"])
    hits = m.recall("aces")
    assert len(hits) == 1
    assert hits[0]["tags"] == ["colormanagement", "aces"]
    m.close()


def test_timestamp_tie_does_not_crash(tmp_path, monkeypatch):
    """Identical timestamps never raise TypeError comparing sqlite3.Row."""
    import td_mcp.memory as mem_mod
    monkeypatch.setattr(mem_mod.time, "time", lambda: 1700000000.0)
    m = SessionMemory(str(tmp_path / "tie.db"))
    m.save("user", "alpha noise setup")
    m.save("user", "alpha noise second")
    hits = m.recall("alpha noise", k=5)
    assert len(hits) == 2
    m.close()


def test_recency_newest_first(tmp_path, monkeypatch):
    """With equal tier and overlap, newer entries come before older ones."""
    import td_mcp.memory as mem_mod
    t = iter([100.0, 200.0])
    monkeypatch.setattr(mem_mod.time, "time", lambda: next(t))
    m = SessionMemory(str(tmp_path / "rec.db"))
    m.save("user", "blur setup first")
    m.save("user", "blur setup second")
    hits = m.recall("blur setup", k=5)
    assert hits[0]["text"] == "blur setup second"
    assert hits[1]["text"] == "blur setup first"
    m.close()


def test_project_scope_and_delete(tmp_path):
    """Explicit path wins over env var; project scoping and delete() work."""
    m = SessionMemory(str(tmp_path / "proj.db"))
    a = m.save("user", "laser calibration", project="show_a")
    b = m.save("user", "laser calibration", project="show_b")
    assert len(m.recall("laser", project="show_a")) == 1
    assert m.recall("laser", project="show_a")[0]["id"] == a["id"]
    assert m.delete(a["id"]) is True
    assert m.delete(a["id"]) is False
    assert m.recall("laser", project="show_a") == []
    assert len(m.recall("laser", project="show_b")) == 1
    assert m.recall("laser", project="show_b")[0]["id"] == b["id"]
    m.close()


def test_migrates_legacy_unindexed_tags_schema(tmp_path):
    """Existing DBs with tags UNINDEXED and no project column migrate cleanly."""
    p = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(p))
    conn.executescript(
        "CREATE VIRTUAL TABLE memory USING fts5("
        "ts UNINDEXED, role UNINDEXED, text, tags UNINDEXED, trust_tier UNINDEXED, "
        "tokenize = 'porter unicode61');"
    )
    conn.execute(
        "INSERT INTO memory(ts, role, text, tags, trust_tier) VALUES (?, ?, ?, ?, ?)",
        (123.0, "user", "legacy record", '["retrotag"]', "personal"),
    )
    conn.commit()
    conn.close()
    m = SessionMemory(str(p))
    assert len(m) == 1
    assert m.recall("retrotag")[0]["text"] == "legacy record"
    m.close()


def test_activity_log_timestamps_and_history_recall(tmp_path, monkeypatch):
    from td_mcp.activity import ActivityLog, history_recall
    from td_mcp.memory import TechniqueStore

    lg = ActivityLog()
    lg.add("td_docs_search", result_summary="ok", duration_ms=1.5)
    entry = lg.list(1)[0]
    assert isinstance(entry["ts"], float) and entry["ts"] > 0
    tsv_line = lg.to_tsv(1).splitlines()[1]
    assert not tsv_line.startswith("\t")

    monkeypatch.setenv("TD_MCP_MEMORY_DB", str(tmp_path / "hr_mem.db"))
    monkeypatch.setenv("TD_MCP_TECHNIQUE_DB", str(tmp_path / "hr_tech.db"))
    mem = SessionMemory()
    mem.save("learned", "feedback loop recipe", trust_tier="official")
    mem.close()
    ts = TechniqueStore()
    ts.add("feedback", {"operators": []}, description="feedback loop")
    ts.close()
    hits = history_recall("feedback", k=5)
    assert any(h["source"] == "session" for h in hits)
    assert any(h["source"] == "technique" for h in hits)
    assert all("score" in h for h in hits)
