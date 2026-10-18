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
