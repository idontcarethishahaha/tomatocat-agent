import asyncio
import json
from datetime import datetime, timedelta

from tomatocat.memory import MemoryEngine as FileMemoryEngine
from tomatocat.memory2.store import VectorMemoryStore
from tomatocat.memory_dream import (
    MemoryDreamer,
    _extract_json,
    _memory_is_healthy,
)


class StaticEmbedder:
    async def embed(self, _text):
        return [1.0, 0.0]


def _seed_journal(memory, entries: int = 5) -> None:
    for index in range(entries):
        memory.add_journal_entry(f"第 {index + 1} 轮对话")


def _dreamer(memory, store, llm, **kwargs):
    return MemoryDreamer(
        memory,
        store,
        llm,
        StaticEmbedder(),
        interval_hours=kwargs.pop("interval_hours", 24),
        min_turns=kwargs.pop("min_turns", 5),
        **kwargs,
    )


def test_should_run_requires_enough_turns(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    dreamer = _dreamer(memory, store, _llm_should_not_run)

    assert dreamer.should_run() is False
    store.close()


def test_should_run_respects_interval(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    _seed_journal(memory, 5)

    memory.write_dream_state(last_dream_at=datetime.now().isoformat(timespec="seconds"))
    assert _dreamer(memory, store, _llm_should_not_run).should_run() is False

    memory.write_dream_state(
        last_dream_at=(datetime.now() - timedelta(hours=25)).isoformat(timespec="seconds")
    )
    assert _dreamer(memory, store, _llm_should_not_run).should_run() is True
    store.close()


def test_should_run_counts_recent_window_after_long_gap(tmp_path):
    """上次整固在 30 天前时，仍应按最近 8 天的对话数判断，而不是停在旧窗口。"""
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    _seed_journal(memory, 5)
    memory.write_dream_state(
        last_dream_at=(datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    )

    assert _dreamer(memory, store, _llm_should_not_run).should_run() is True
    store.close()


def test_should_run_backs_off_after_failure(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    _seed_journal(memory, 5)

    memory.write_dream_state(last_failed_at=datetime.now().isoformat(timespec="seconds"))
    assert _dreamer(memory, store, _llm_should_not_run).should_run() is False

    memory.write_dream_state(
        last_failed_at=(datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds")
    )
    assert _dreamer(memory, store, _llm_should_not_run).should_run() is True
    store.close()


def test_run_skips_when_gates_not_met(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    result = asyncio.run(_dreamer(memory, store, _llm_should_not_run).run())

    assert result.status == "skipped"
    store.close()


def test_extract_json_handles_code_fence_and_noise():
    payload = {"memory_md": "# 用户长期记忆", "vector_ops": []}
    wrapped = "先说明一下：\n```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```\n完毕"

    assert _extract_json(wrapped) == payload
    assert _extract_json("没有 JSON") is None
    assert _extract_json("") is None


def test_memory_is_healthy_rejects_shrinking_or_broken_memory():
    old = "# 用户长期记忆\n## 用户偏好\n- a\n- b\n- c\n- d\n- e\n"

    assert _memory_is_healthy(old, "# 用户长期记忆\n## 用户偏好\n- 只剩一条\n") is False
    assert _memory_is_healthy(old, "用户偏好：合并后一句话") is False
    assert _memory_is_healthy(old, "# 用户长期记忆\n## 用户偏好\n- a\n- b\n- c\n") is True


def test_dream_merges_and_supersedes_vector_items(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    old_memory = (
        "# 用户长期记忆\n"
        "## 用户事实\n- 用户在做 WMS 后端开发\n"
        "## 用户偏好\n- 用户喜欢喝绿茶\n- 用户喜欢喝绿茶（重复）\n"
    )
    memory.update_memory_md(old_memory)
    _seed_journal(memory, 5)

    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)

    async def seed():
        first = await store.add("preference", "用户喜欢喝绿茶", embedding=[1.0, 0.0])
        second = await store.add("preference", "用户爱喝绿茶", embedding=[1.0, 0.0])
        stale = await store.add("preference", "用户喜欢喝红茶", embedding=[0.0, 1.0])
        return first, second, stale

    first, second, stale = asyncio.run(seed())
    pairs = store.find_similar_pairs(threshold=0.86)
    assert any({p[0].id, p[1].id} == {first.id, second.id} for p in pairs)

    new_memory = (
        "# 用户长期记忆\n"
        "## 用户事实\n- 用户在做 WMS 后端开发\n"
        "## 用户偏好\n- 用户喜欢喝绿茶\n"
    )

    def llm(_prompt):
        payload = {
            "memory_md": new_memory,
            "vector_ops": [
                {
                    "op": "merge",
                    "keep_id": first.id,
                    "drop_ids": [second.id],
                    "summary": "用户喜欢喝绿茶",
                    "reason": "同义重复",
                },
                {"op": "supersede", "ids": [stale.id], "reason": "偏好变化"},
            ],
            "insights": ["用户的口味偏好稳定"],
        }
        return json.dumps(payload, ensure_ascii=False)

    async def run_dream():
        return await _dreamer(memory, store, _llm_from(llm)).run(force=True)

    result = asyncio.run(run_dream())

    assert result.status == "completed"
    assert result.merged == 1
    assert result.superseded == 2
    assert memory.get_memory_md().strip() == new_memory.strip()
    log_text = (tmp_path / "memory" / "DREAM_LOG.md").read_text("utf-8")
    assert "合并向量记忆: 1 组" in log_text
    assert "标记取代: 2 条" in log_text

    active_ids = {item.id for item in store.get_recent(7)}
    assert first.id in active_ids
    assert second.id not in active_ids
    assert stale.id not in active_ids
    assert memory.read_dream_state()["last_status"] == "completed"
    store.close()


def test_dream_keeps_original_memory_when_guard_blocks(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    old_memory = (
        "# 用户长期记忆\n## 用户偏好\n- a\n- b\n- c\n- d\n- e\n"
    )
    memory.update_memory_md(old_memory)
    _seed_journal(memory, 5)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)

    def llm(_prompt):
        return json.dumps({"memory_md": "# 用户长期记忆\n- 一条", "vector_ops": []})

    result = asyncio.run(_dreamer(memory, store, _llm_from(llm)).run(force=True))

    assert result.status == "completed"
    assert memory.get_memory_md() == old_memory
    assert "护栏" in result.reason
    store.close()


def test_dream_fails_on_unparsable_llm_output(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    _seed_journal(memory, 5)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)

    result = asyncio.run(
        _dreamer(memory, store, _llm_from(lambda _p: "我不知道")).run(force=True)
    )

    assert result.status == "failed"
    state = memory.read_dream_state()
    assert state["last_status"] == "failed"
    # 失败不应占用 24h 整固额度，只记录失败时刻用于冷却
    assert "last_dream_at" not in state
    assert "last_failed_at" in state
    store.close()


def test_run_records_failure_state_on_exception(tmp_path):
    """模型调用抛异常时也要写失败时刻，后台循环才不会每 30 分钟重试一次。"""
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    _seed_journal(memory, 5)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)

    async def boom(_prompt):
        raise RuntimeError("网络错误")

    result = asyncio.run(_dreamer(memory, store, boom).run(force=True))

    assert result.status == "failed"
    state = memory.read_dream_state()
    assert state["last_status"] == "failed"
    assert "last_failed_at" in state
    assert "last_dream_at" not in state
    assert _dreamer(memory, store, _llm_should_not_run).should_run() is False
    store.close()


def test_run_returns_busy_when_lock_held(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    dreamer = _dreamer(memory, store, _llm_should_not_run)

    async def scenario():
        async with dreamer._lock:
            return await dreamer.run(force=True)

    assert asyncio.run(scenario()).status == "busy"
    store.close()


def test_store_supersede_keeps_row_for_audit(tmp_path):
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    item = asyncio.run(store.add("preference", "用户喜欢红茶", embedding=[1.0, 0.0]))

    assert store.mark_superseded([item.id], reason="被取代") == 1
    assert store.mark_superseded([item.id], reason="重复标记") == 0
    assert store.get_recent(7) == []

    rows = store._conn.execute(
        "SELECT status, superseded_by FROM memory_items WHERE id = ?", (item.id,)
    ).fetchall()
    assert rows[0][0] == "superseded"
    store.close()


def _llm_from(fn):
    async def call(_prompt):
        return fn(_prompt)

    return call


async def _llm_should_not_run(_prompt):
    raise AssertionError("不该调用模型")


def test_run_skips_oversized_memory_instead_of_truncating(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    big = "# 用户长期记忆\n## 用户事实\n" + "\n".join(
        f"- 第 {index} 条记忆内容" for index in range(800)
    )
    memory.update_memory_md(big)
    _seed_journal(memory, 5)

    result = asyncio.run(
        _dreamer(memory, store, _llm_should_not_run).run(force=True)
    )

    assert result.status == "skipped"
    assert "上限" in result.reason
    assert memory.get_memory_md().strip() == big.strip()
    store.close()


def test_search_skips_vectors_with_mismatched_dimension(tmp_path):
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    asyncio.run(store.add("preference", "likes green tea", embedding=[1.0, 0.0]))

    # 换 embedding 模型后查询向量维度变化，旧向量应被跳过而不是抛 ValueError
    hits = store.search(
        query_embedding=[1.0, 0.0, 0.0], query_text="green tea", top_k=1
    )
    keyword_hits = store.search_by_keywords(["green", "tea"], top_k=1)

    assert keyword_hits[0].item.summary == "likes green tea"
    assert hits[0].match_type == "keyword"
    store.close()


def test_prune_superseded_only_archives_expired_items(tmp_path):
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)

    async def seed():
        old = await store.add("preference", "旧偏好", embedding=[1.0, 0.0])
        recent = await store.add("preference", "近期偏好", embedding=[1.0, 0.0])
        return old, recent

    old, recent = asyncio.run(seed())
    assert store.mark_superseded([old.id, recent.id], reason="被取代") == 2

    # 把旧条目回拨到 40 天前，近期条目保持刚被取代的时间
    stale_iso = (datetime.now() - timedelta(days=40)).isoformat()
    store._conn.execute(
        "UPDATE memory_items SET updated_at = ? WHERE id = ?", (stale_iso, old.id)
    )
    store._conn.commit()

    archived = store.prune_superseded(30)
    assert [item.id for item in archived] == [old.id]
    assert archived[0].summary == "旧偏好"
    assert store._conn.execute(
        "SELECT COUNT(*) FROM memory_items WHERE id = ?", (old.id,)
    ).fetchone()[0] == 0
    assert store._conn.execute(
        "SELECT COUNT(*) FROM memory_embeddings WHERE item_id = ?", (old.id,)
    ).fetchone()[0] == 0
    assert store._conn.execute(
        "SELECT COUNT(*) FROM memory_items WHERE id = ?", (recent.id,)
    ).fetchone()[0] == 1
    assert old.id not in store._embedding_cache
    # 保留期非法时不归档
    assert store.prune_superseded(0) == []
    store.close()


def test_dream_archives_expired_superseded_items(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    old_memory = "# 用户长期记忆\n## 用户偏好\n- 用户喜欢喝绿茶\n"
    memory.update_memory_md(old_memory)
    _seed_journal(memory, 5)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)

    item = asyncio.run(store.add("preference", "用户喜欢红茶", embedding=[1.0, 0.0]))
    assert store.mark_superseded([item.id], reason="偏好变化") == 1
    stale_iso = (datetime.now() - timedelta(days=40)).isoformat()
    store._conn.execute(
        "UPDATE memory_items SET updated_at = ? WHERE id = ?", (stale_iso, item.id)
    )
    store._conn.commit()

    def llm(_prompt):
        return json.dumps(
            {"memory_md": old_memory, "vector_ops": [], "insights": []},
            ensure_ascii=False,
        )

    result = asyncio.run(_dreamer(memory, store, _llm_from(llm)).run(force=True))

    assert result.status == "completed"
    assert result.archived == 1
    log_text = (tmp_path / "memory" / "DREAM_LOG.md").read_text("utf-8")
    assert "归档被取代记忆: 1 条" in log_text
    assert f"[{item.id}]" in log_text
    assert "用户喜欢红茶" in log_text
    store.close()


def test_dream_archives_even_when_llm_fails(tmp_path):
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    memory.update_memory_md("# 用户长期记忆\n## 用户偏好\n- 用户喜欢喝绿茶\n")
    _seed_journal(memory, 5)
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)

    item = asyncio.run(store.add("preference", "用户喜欢红茶", embedding=[1.0, 0.0]))
    assert store.mark_superseded([item.id], reason="偏好变化") == 1
    stale_iso = (datetime.now() - timedelta(days=40)).isoformat()
    store._conn.execute(
        "UPDATE memory_items SET updated_at = ? WHERE id = ?", (stale_iso, item.id)
    )
    store._conn.commit()

    result = asyncio.run(
        _dreamer(memory, store, _llm_from(lambda _p: "我不知道")).run(force=True)
    )

    assert result.status == "failed"
    assert result.archived == 1
    log_text = (tmp_path / "memory" / "DREAM_LOG.md").read_text("utf-8")
    assert "归档被取代记忆: 1 条" in log_text
    store.close()


def test_dream_archives_when_gates_not_met(tmp_path):
    """没有足够对话时也会顺带归档超期记忆，避免长期不整固导致堆积。"""
    memory = FileMemoryEngine(tmp_path, vector_enabled=False)
    memory.update_memory_md("# 用户长期记忆\n## 用户偏好\n- 用户喜欢喝绿茶\n")
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)

    item = asyncio.run(store.add("preference", "用户喜欢红茶", embedding=[1.0, 0.0]))
    assert store.mark_superseded([item.id], reason="偏好变化") == 1
    stale_iso = (datetime.now() - timedelta(days=40)).isoformat()
    store._conn.execute(
        "UPDATE memory_items SET updated_at = ? WHERE id = ?", (stale_iso, item.id)
    )
    store._conn.commit()

    result = asyncio.run(_dreamer(memory, store, _llm_should_not_run).run())

    assert result.status == "skipped"
    assert result.archived == 1
    log_text = (tmp_path / "memory" / "DREAM_LOG.md").read_text("utf-8")
    assert "归档被取代记忆: 1 条" in log_text
    store.close()


def test_add_follows_new_embedding_dimension(tmp_path):
    store = VectorMemoryStore(tmp_path / "memory.db", vec_dim=2)
    asyncio.run(store.add("preference", "old dim", embedding=[1.0, 0.0]))
    asyncio.run(store.add("preference", "new dim", embedding=[1.0, 0.0, 0.0]))

    assert store.vec_dim == 3
    assert store.dimension_counts() == {2: 1, 3: 1}
    store.close()
