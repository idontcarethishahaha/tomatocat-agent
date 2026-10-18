"""可观测升级的单测：usage 提取、事件加厚、DB 迁移、脱敏。"""
from types import SimpleNamespace

from tomatocat.agent.llm import _extract_usage


def test_extract_usage_full():
    usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=20,
        prompt_tokens_details=SimpleNamespace(cached_tokens=64),
    )
    assert _extract_usage(usage) == (100, 20, 64)


def test_extract_usage_without_details():
    usage = SimpleNamespace(prompt_tokens=50, completion_tokens=10)
    assert _extract_usage(usage) == (50, 10, 0)


def test_extract_usage_none():
    assert _extract_usage(None) == (0, 0, 0)


from tomatocat.bus import MemoryWritten, RetrievalCompleted, TurnCommitted
from tomatocat.observe_ctx import current_turn_id


def test_turn_committed_backward_compatible():
    ev = TurnCommitted(
        session_key="s1", input_message="hi", assistant_response="yo",
        tools_used=["memory_search"],
    )
    assert ev.tool_calls == []
    assert ev.turn_id is None
    assert ev.react_iteration_count is None


def test_turn_committed_enriched():
    ev = TurnCommitted(
        session_key="s1", input_message="hi", assistant_response="yo",
        tools_used=["a"], turn_id="abc123",
        tool_calls=[{"name": "a", "args": "{}", "result": "ok", "status": "done"}],
        react_iteration_count=2, react_input_sum_tokens=300,
        react_input_peak_tokens=200, react_final_input_tokens=150,
        react_cache_prompt_tokens=300, react_cache_hit_tokens=64,
        history_messages=12, history_chars=3456, prompt_tokens=150,
    )
    assert ev.turn_id == "abc123"
    assert ev.tool_calls[0]["name"] == "a"
    assert ev.prompt_tokens == 150


def test_bus_events_carry_turn_id():
    rag = RetrievalCompleted(session_key="s1", query="q", hits=[], turn_id="t1")
    mem = MemoryWritten(session_key="s1", source_ref="r", action="add", turn_id="t1")
    assert rag.turn_id == "t1" and mem.turn_id == "t1"


def test_turn_context_var():
    assert current_turn_id.get() is None
    token = current_turn_id.set("turn-xyz")
    try:
        assert current_turn_id.get() == "turn-xyz"
    finally:
        current_turn_id.reset(token)
    assert current_turn_id.get() is None


import sqlite3
from pathlib import Path

from plugins.observe.db import open_db
from plugins.observe.events import TurnTrace
from plugins.observe.writer import TraceWriter, _serialize_tool_calls


def _turn_trace(**over):
    base = dict(
        source="agent", session_key="s1", user_msg="hi", llm_output="yo",
        raw_llm_output=None, meme_tag=None, meme_media_count=None,
        tool_calls=[{"name": "t", "args": "x" * 400, "result": "r" * 600, "status": "done"}],
        tool_chain_json=None, history_window=None, history_messages=5,
        history_chars=120, history_tokens=None, prompt_tokens=90,
        next_turn_baseline_tokens=None, react_iteration_count=1,
        react_input_sum_tokens=90, react_input_peak_tokens=90,
        react_final_input_tokens=90, react_cache_prompt_tokens=90,
        react_cache_hit_tokens=10, error=None, turn_id="turn-1",
    )
    base.update(over)
    return TurnTrace(**base)


def test_db_has_turn_id_on_all_tables(tmp_path):
    conn = open_db(tmp_path / "observe.db")
    for table in ("turns", "rag_queries", "memory_writes"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        assert "turn_id" in cols, table
    conn.close()


def test_migrates_existing_db_without_turn_id(tmp_path):
    db_path = tmp_path / "observe.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT)")
    conn.commit()
    conn.close()
    conn = open_db(db_path)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(turns)").fetchall()}
    assert "turn_id" in cols
    conn.close()


def test_serialize_tool_calls_truncates():
    out = _serialize_tool_calls([{"name": "t", "args": "a" * 400, "result": "r" * 600}])
    import json as _json
    data = _json.loads(out)
    assert len(data[0]["args"]) == 300
    assert len(data[0]["result"]) == 500


def test_writer_persists_turn_id_and_stats(tmp_path):
    import asyncio

    async def _run():
        writer = TraceWriter(tmp_path / "observe.db")
        task = asyncio.create_task(writer.run())
        await asyncio.sleep(0.05)
        writer.emit(_turn_trace())
        await writer.drain()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(_run())
    conn = sqlite3.connect(str(tmp_path / "observe.db"))
    row = conn.execute(
        "SELECT turn_id, react_input_sum_tokens, history_chars, tool_calls FROM turns"
    ).fetchone()
    conn.close()
    assert row[0] == "turn-1"
    assert row[1] == 90
    assert row[2] == 120
    assert '"name": "t"' in row[3]


from plugins.observe.langfuse_sink import build_maskers, mask_text


def test_mask_text_default_patterns():
    maskers = build_maskers([])
    text = "我的 key 是 sk-abcdefgh12345678，电话 13812345678"
    out = mask_text(text, maskers)
    assert "sk-abcdefgh12345678" not in out
    assert "13812345678" not in out
    assert "[masked]" in out


def test_mask_text_custom_and_empty():
    maskers = build_maskers([r"吴文"])
    assert mask_text("吴文的猫", maskers) == "[masked]的猫"
    assert mask_text(None, maskers) is None
    assert mask_text("", maskers) == ""
