"""向量记忆存储 - SQLite + numpy 余弦相似度

参考 tomatocat 的 memory2/store.py，做了简化：
- SQLite 存元数据（id, type, summary, content_hash, extra_json 等）
- embedding 向量存到单独文件（每个向量一个 .npy 文件），或存到 SQLite BLOB
- 用 numpy 做余弦相似度计算（纯 Python，不需要 sqlite_vec 扩展）
- 支持记忆类型：preference / event / procedure / profile
- 支持强化计数（reinforcement）
- 支持语义检索 + 关键词匹配混合排序
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as _tz_utc
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_items (
    id            TEXT PRIMARY KEY,
    memory_type   TEXT NOT NULL,
    summary       TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    reinforcement INTEGER NOT NULL DEFAULT 1,
    emotional_weight INTEGER NOT NULL DEFAULT 0,
    bond_snapshot INTEGER NOT NULL DEFAULT 0,
    session_key   TEXT NOT NULL DEFAULT '',
    source_kind   TEXT NOT NULL DEFAULT '',
    confidence    REAL NOT NULL DEFAULT 1.0,
    source_trust  REAL NOT NULL DEFAULT 1.0,
    extra_json    TEXT,
    source_ref    TEXT,
    happened_at   TEXT,
    status        TEXT NOT NULL DEFAULT 'active',
    superseded_by TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_items_type_status
    ON memory_items (memory_type, status);
CREATE INDEX IF NOT EXISTS ix_items_happened_at
    ON memory_items (happened_at);
CREATE TABLE IF NOT EXISTS memory_embeddings (
    item_id    TEXT PRIMARY KEY,
    embedding  BLOB NOT NULL,
    dims       INTEGER NOT NULL,
    FOREIGN KEY (item_id) REFERENCES memory_items(id) ON DELETE CASCADE
);
"""


@dataclass
class MemoryItem:
    id: str
    memory_type: str  # preference / event / procedure / profile
    summary: str
    content_hash: str
    reinforcement: int = 1
    emotional_weight: int = 0
    bond_snapshot: int = 0
    session_key: str = ""
    source_kind: str = ""
    confidence: float = 1.0
    source_trust: float = 1.0
    extra: dict[str, Any] = field(default_factory=dict)
    source_ref: str | None = None
    happened_at: str | None = None
    status: str = "active"
    superseded_by: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "MemoryItem":
        extra = {}
        if row["extra_json"]:
            try:
                extra = json.loads(row["extra_json"])
            except Exception:
                extra = {}
        return cls(
            id=row["id"],
            memory_type=row["memory_type"],
            summary=row["summary"],
            content_hash=row["content_hash"],
            reinforcement=row["reinforcement"],
            emotional_weight=row["emotional_weight"],
            bond_snapshot=(
                row["bond_snapshot"] if "bond_snapshot" in row.keys() else 0
            ),
            session_key=row["session_key"],
            source_kind=row["source_kind"],
            confidence=row["confidence"],
            source_trust=row["source_trust"],
            extra=extra,
            source_ref=row["source_ref"],
            happened_at=row["happened_at"],
            status=row["status"],
            superseded_by=row["superseded_by"] if "superseded_by" in row.keys() else None,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass
class MemoryHit:
    item: MemoryItem
    score: float  # 相似度分数 0-1
    match_type: str  # semantic / keyword / hybrid


def _now_iso() -> str:
    return datetime.now(_tz_utc.utc).isoformat()


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """计算两个向量的余弦相似度"""
    dot = np.dot(a, b)
    norm_a = np.linalg.norm(a)
    norm_b = np.linalg.norm(b)
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return float(dot / (norm_a * norm_b))


class VectorMemoryStore:
    """向量记忆存储"""

    def __init__(self, db_path: Path, vec_dim: int = 1024) -> None:
        self.db_path = Path(db_path)
        self.vec_dim = vec_dim
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._embedding_cache: dict[str, np.ndarray] = {}
        self._dim_warned = False
        self._init_db()

    def _init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        columns = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(memory_items)").fetchall()
        }
        migrations = {
            "session_key": "TEXT NOT NULL DEFAULT ''",
            "source_kind": "TEXT NOT NULL DEFAULT ''",
            "confidence": "REAL NOT NULL DEFAULT 1.0",
            "source_trust": "REAL NOT NULL DEFAULT 1.0",
            "superseded_by": "TEXT",
            "bond_snapshot": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, declaration in migrations.items():
            if name not in columns:
                self._conn.execute(
                    f"ALTER TABLE memory_items ADD COLUMN {name} {declaration}"
                )
        self._conn.execute("DROP INDEX IF EXISTS ux_items_hash")
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_items_hash_scope "
            "ON memory_items (content_hash, memory_type, session_key)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_items_session_status "
            "ON memory_items (session_key, status)"
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._conn:
                self._conn.close()
                self._conn = None
            self._embedding_cache.clear()

    # ── 写入 ──────────────────────────────────────────────────

    async def add(
        self,
        memory_type: str,
        summary: str,
        embedding: list[float] | None = None,
        extra: dict[str, Any] | None = None,
        source_ref: str | None = None,
        happened_at: str | None = None,
        emotional_weight: int = 0,
        bond_snapshot: int = 0,
        session_key: str = "",
        source_kind: str = "",
        confidence: float = 1.0,
        source_trust: float = 1.0,
    ) -> MemoryItem:
        """添加一条记忆。如果 content_hash 已存在，则强化计数 +1。"""
        content_h = _content_hash(summary + "|" + memory_type)

        with self._lock:
            assert self._conn is not None

            # 检查是否已存在
            row = self._conn.execute(
                "SELECT * FROM memory_items WHERE content_hash = ? AND memory_type = ? AND session_key = ?",
                (content_h, memory_type, session_key),
            ).fetchone()

            now = _now_iso()

            if row:
                # 已存在，强化；若曾被整固标记为 superseded，用户再次提起视为重新确认
                item_id = row["id"]
                self._conn.execute(
                    "UPDATE memory_items SET reinforcement = reinforcement + 1, "
                    "emotional_weight = MAX(emotional_weight, ?), "
                    "bond_snapshot = MAX(bond_snapshot, ?), updated_at = ?, "
                    "status = 'active', superseded_by = NULL WHERE id = ?",
                    (emotional_weight, bond_snapshot, now, item_id),
                )
                self._conn.commit()
                updated = self._conn.execute(
                    "SELECT * FROM memory_items WHERE id = ?", (item_id,)
                ).fetchone()
                logger.info("[memory2] 记忆强化: %s (count=%d)", item_id, row["reinforcement"] + 1)
                return MemoryItem.from_row(updated)

            # 新建
            item_id = uuid.uuid4().hex[:12]
            extra_json = json.dumps(extra or {}, ensure_ascii=False)

            self._conn.execute(
                """INSERT INTO memory_items
                   (id, memory_type, summary, content_hash, reinforcement, emotional_weight,
                    bond_snapshot, session_key, source_kind, confidence, source_trust, extra_json,
                    source_ref, happened_at, status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)""",
                (
                    item_id, memory_type, summary, content_h, emotional_weight,
                    bond_snapshot, session_key, source_kind, confidence, source_trust, extra_json,
                    source_ref, happened_at, now, now,
                ),
            )

            # 存 embedding
            if embedding is not None:
                vec = np.array(embedding, dtype=np.float32)
                if len(embedding) != self.vec_dim:
                    logger.warning(
                        "[memory2] embedding 维度 %d 与记忆库配置 %d 不一致，"
                        "旧维度向量将不再参与语义检索；如需完整恢复请清空 "
                        "memory_embeddings 后重建",
                        len(embedding),
                        self.vec_dim,
                    )
                    # 跟随当前模型维度，保证新写入的记忆能被检索到
                    self.vec_dim = len(embedding)
                self._conn.execute(
                    "INSERT INTO memory_embeddings (item_id, embedding, dims) VALUES (?, ?, ?)",
                    (item_id, vec.tobytes(), len(embedding)),
                )
                self._embedding_cache[item_id] = vec

            self._conn.commit()
            logger.info("[memory2] 新记忆: [%s] %s (id=%s)", memory_type, summary[:50], item_id)

            row = self._conn.execute(
                "SELECT * FROM memory_items WHERE id = ?", (item_id,)
            ).fetchone()
            return MemoryItem.from_row(row)

    def delete(self, item_id: str, *, session_key: str | None = None) -> bool:
        """删除一条记忆"""
        with self._lock:
            assert self._conn is not None
            if session_key is None:
                deleted = self._conn.execute(
                    "DELETE FROM memory_items WHERE id = ?", (item_id,)
                ).rowcount
            else:
                deleted = self._conn.execute(
                    "DELETE FROM memory_items WHERE id = ? AND session_key = ?",
                    (item_id, session_key),
                ).rowcount
            self._conn.commit()
            self._embedding_cache.pop(item_id, None)
            return deleted == 1

    # ── 检索 ──────────────────────────────────────────────────

    def search_by_embedding(
        self,
        query_embedding: list[float],
        *,
        top_k: int = 5,
        min_score: float = 0.3,
        session_key: str | None = None,
    ) -> list[MemoryHit]:
        """Run only semantic retrieval against stored embeddings."""
        return self.search(
            query_embedding=query_embedding,
            top_k=top_k,
            min_score=min_score,
            session_key=session_key,
        )

    def search_by_keywords(
        self,
        keywords: list[str],
        *,
        top_k: int = 5,
        min_score: float = 0.01,
        session_key: str | None = None,
    ) -> list[MemoryHit]:
        """Run only keyword retrieval for pre-tokenized query terms."""
        query_text = " ".join(token.strip() for token in keywords if token.strip())
        if not query_text:
            return []
        return self.search(
            query_text=query_text,
            top_k=top_k,
            min_score=min_score,
            session_key=session_key,
        )

    def search(
        self,
        query_embedding: list[float] | None = None,
        query_text: str = "",
        memory_types: list[str] | None = None,
        top_k: int = 5,
        min_score: float = 0.3,
        session_key: str | None = None,
    ) -> list[MemoryHit]:
        """混合检索：语义 + 关键词

        Args:
            query_embedding: 查询向量（用于语义检索）
            query_text: 查询文本（用于关键词匹配）
            memory_types: 限定记忆类型，None 表示不限
            top_k: 返回前 N 条
            min_score: 最低相似度分数
        """
        with self._lock:
            assert self._conn is not None

            # 1. 加载所有活跃记忆的 embedding
            type_filter = ""
            params: list[Any] = []
            scope_filter = ""
            if session_key is not None:
                scope_filter = "AND session_key = ?"
                params.append(session_key)
            if memory_types:
                placeholders = ",".join("?" * len(memory_types))
                type_filter = f"AND memory_type IN ({placeholders})"
                params.extend(memory_types)

            rows = self._conn.execute(
                f"""SELECT mi.*, me.embedding, me.dims
                    FROM memory_items mi
                    LEFT JOIN memory_embeddings me ON mi.id = me.item_id
                    WHERE mi.status = 'active' {scope_filter} {type_filter}
                    ORDER BY mi.reinforcement DESC, mi.updated_at DESC""",
                params,
            ).fetchall()

            if not rows:
                return []

            # 2. 计算每个记忆的分数
            query_vec = np.array(query_embedding, dtype=np.float32) if query_embedding else None
            hits: list[MemoryHit] = []

            for row in rows:
                item = MemoryItem.from_row(row)
                score = 0.0
                match_type = "keyword"

                # 语义相似度
                if query_vec is not None and row["embedding"] is not None:
                    vec_bytes = row["embedding"]
                    if item.id in self._embedding_cache:
                        vec = self._embedding_cache[item.id]
                    else:
                        vec = np.frombuffer(vec_bytes, dtype=np.float32)
                        self._embedding_cache[item.id] = vec

                    if vec.shape[0] != query_vec.shape[0]:
                        # 换了 embedding 模型后旧向量维度不同，跳过而不是让 numpy 报错
                        if not self._dim_warned:
                            self._dim_warned = True
                            logger.warning(
                                "[memory2] 存在维度 %d 的旧向量，与当前查询维度 %d "
                                "不一致，已跳过这些记忆；建议清空 memory_embeddings 重建",
                                vec.shape[0],
                                query_vec.shape[0],
                            )
                    else:
                        sim = _cosine_similarity(query_vec, vec)
                        # 映射到 0-1 范围（余弦相似度范围 -1 到 1）
                        semantic_score = (sim + 1) / 2
                        score = semantic_score
                        match_type = "semantic"

                # 关键词匹配加分
                if query_text:
                    kw_score = _keyword_score(query_text, item.summary)
                    if kw_score > 0:
                        if score > 0:
                            score = 0.7 * score + 0.3 * kw_score
                            match_type = "hybrid"
                        else:
                            score = kw_score
                            match_type = "keyword"

                # 强化加权
                boost = 1.0 + min(item.reinforcement - 1, 5) * 0.05  # 最多 +25%
                score *= boost * item.confidence * item.source_trust * _time_decay(item)

                # 情绪加权：情绪越强烈的记忆越容易被想起，最多 +15%
                if item.emotional_weight > 0:
                    score *= 1.0 + 0.15 * (min(item.emotional_weight, 10) - 1) / 9.0

                # 关系加权：形成于亲近阶段的记忆更显著，最多 +15%
                if item.bond_snapshot > 0:
                    score *= 1.0 + 0.15 * min(item.bond_snapshot, 100) / 100.0

                if score >= min_score:
                    hits.append(MemoryHit(item=item, score=min(score, 1.0), match_type=match_type))

            # 3. 排序并返回 top_k
            hits.sort(key=lambda h: h.score, reverse=True)
            return hits[:top_k]

    def reinforce(self, item_id: str, *, session_key: str | None = None) -> bool:
        """Increase reinforcement for an existing memory."""
        with self._lock:
            assert self._conn is not None
            if session_key is None:
                cursor = self._conn.execute(
                    "UPDATE memory_items SET reinforcement = reinforcement + 1, updated_at = ? WHERE id = ?",
                    (_now_iso(), item_id),
                )
            else:
                cursor = self._conn.execute(
                    "UPDATE memory_items SET reinforcement = reinforcement + 1, updated_at = ? WHERE id = ? AND session_key = ?",
                    (_now_iso(), item_id, session_key),
                )
            self._conn.commit()
            return cursor.rowcount == 1

    # ── 整固（dream）支持 ──────────────────────────────────

    def dimension_counts(self) -> dict[int, int]:
        """统计库中各向量维度的条数，用于启动时发现模型切换导致的索引失配。"""
        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT dims, COUNT(*) AS n FROM memory_embeddings GROUP BY dims"
            ).fetchall()
        return {int(row["dims"]): int(row["n"]) for row in rows}

    def get_recent(self, days: int = 7, limit: int = 80) -> list[MemoryItem]:
        """取最近 N 天内活跃的记忆，作为整固候选。"""
        since = (datetime.now(_tz_utc.utc) - timedelta(days=max(days, 1))).isoformat()
        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                """SELECT * FROM memory_items
                   WHERE status = 'active' AND updated_at >= ?
                   ORDER BY updated_at DESC
                   LIMIT ?""",
                (since, limit),
            ).fetchall()
            return [MemoryItem.from_row(r) for r in rows]

    def find_similar_pairs(
        self,
        threshold: float = 0.86,
        limit: int = 20,
        max_items: int = 300,
    ) -> list[tuple[MemoryItem, MemoryItem, float]]:
        """本地计算语义近重复的记忆对，供整固时判定合并。"""
        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                """SELECT mi.*, me.embedding AS _embedding
                   FROM memory_items mi
                   JOIN memory_embeddings me ON mi.id = me.item_id
                   WHERE mi.status = 'active' AND me.dims = ?
                   ORDER BY mi.updated_at DESC
                   LIMIT ?""",
                (self.vec_dim, max_items),
            ).fetchall()

        if len(rows) < 2:
            return []

        items = [MemoryItem.from_row(row) for row in rows]
        matrix = np.vstack(
            [np.frombuffer(row["_embedding"], dtype=np.float32) for row in rows]
        )
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0.0] = 1.0
        unit = matrix / norms
        sims = unit @ unit.T

        pairs: list[tuple[MemoryItem, MemoryItem, float]] = []
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                similarity = float(sims[i][j])
                if similarity >= threshold:
                    pairs.append((items[i], items[j], similarity))
        pairs.sort(key=lambda pair: pair[2], reverse=True)
        return pairs[:limit]

    def mark_superseded(
        self,
        ids: list[str],
        *,
        superseded_by: str = "",
        reason: str = "",
    ) -> int:
        """把记忆标记为被取代，保留原文以便审计，不物理删除。"""
        changed = 0
        with self._lock:
            assert self._conn is not None
            for item_id in dict.fromkeys(ids):
                row = self._conn.execute(
                    "SELECT * FROM memory_items WHERE id = ?", (item_id,)
                ).fetchone()
                if not row or row["status"] != "active":
                    continue
                extra: dict[str, Any] = {}
                if row["extra_json"]:
                    try:
                        parsed = json.loads(row["extra_json"])
                        if isinstance(parsed, dict):
                            extra = parsed
                    except Exception:
                        extra = {}
                if reason:
                    extra["superseded_reason"] = reason[:200]
                self._conn.execute(
                    "UPDATE memory_items SET status = 'superseded', superseded_by = ?, "
                    "extra_json = ?, updated_at = ? WHERE id = ?",
                    (
                        superseded_by or None,
                        json.dumps(extra, ensure_ascii=False),
                        _now_iso(),
                        item_id,
                    ),
                )
                changed += 1
            self._conn.commit()
        return changed

    def update_summary(
        self,
        item_id: str,
        summary: str,
        embedding: list[float] | None = None,
    ) -> bool:
        """把合并后的摘要写回保留条目；摘要与现有条目撞车时放弃合并。"""
        with self._lock:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT * FROM memory_items WHERE id = ?", (item_id,)
            ).fetchone()
            if not row:
                return False
            new_hash = _content_hash(summary + "|" + row["memory_type"])
            try:
                self._conn.execute(
                    "UPDATE memory_items SET summary = ?, content_hash = ?, updated_at = ? "
                    "WHERE id = ?",
                    (summary, new_hash, _now_iso(), item_id),
                )
                if embedding is not None:
                    vec = np.array(embedding, dtype=np.float32)
                    self._conn.execute(
                        "DELETE FROM memory_embeddings WHERE item_id = ?", (item_id,)
                    )
                    self._conn.execute(
                        "INSERT INTO memory_embeddings (item_id, embedding, dims) "
                        "VALUES (?, ?, ?)",
                        (item_id, vec.tobytes(), len(embedding)),
                    )
                    self._embedding_cache[item_id] = vec
                self._conn.commit()
            except sqlite3.IntegrityError:
                self._conn.rollback()
                logger.warning("[memory2] 合并摘要与现有记忆冲突，保留原条目 id=%s", item_id)
                return False
        return True

    def prune_superseded(
        self, older_than_days: int = 30, limit: int = 500
    ) -> list[MemoryItem]:
        """物理归档超过保留期的被取代记忆（连同向量），返回被删条目。

        被取代条目只用于短期审计，长期留在库里会持续膨胀；返回删除前的
        MemoryItem 便于调用方留档明细。
        """
        if older_than_days < 1:
            return []
        cutoff = (
            datetime.now(_tz_utc.utc) - timedelta(days=older_than_days)
        ).isoformat()
        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                """SELECT * FROM memory_items
                   WHERE status = 'superseded' AND updated_at < ?
                   ORDER BY updated_at ASC LIMIT ?""",
                (cutoff, max(1, int(limit))),
            ).fetchall()
            if not rows:
                return []
            items = [MemoryItem.from_row(row) for row in rows]
            ids = [item.id for item in items]
            placeholders = ",".join("?" * len(ids))
            self._conn.execute(
                f"DELETE FROM memory_embeddings WHERE item_id IN ({placeholders})",
                ids,
            )
            self._conn.execute(
                f"DELETE FROM memory_items WHERE id IN ({placeholders})", ids
            )
            self._conn.commit()
            for item_id in ids:
                self._embedding_cache.pop(item_id, None)
        logger.info(
            "[memory2] 已归档 %d 条超过 %d 天的被取代记忆",
            len(items),
            older_than_days,
        )
        return items

    def get_all(self, memory_type: str | None = None, limit: int = 100) -> list[MemoryItem]:
        """获取所有记忆（用于调试/查看）"""
        with self._lock:
            assert self._conn is not None
            if memory_type:
                rows = self._conn.execute(
                    """SELECT * FROM memory_items
                       WHERE status = 'active' AND memory_type = ?
                       ORDER BY reinforcement DESC, updated_at DESC
                       LIMIT ?""",
                    (memory_type, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """SELECT * FROM memory_items
                       WHERE status = 'active'
                       ORDER BY memory_type, reinforcement DESC, updated_at DESC
                       LIMIT ?""",
                    (limit,),
                ).fetchall()
            return [MemoryItem.from_row(r) for r in rows]

    def list_items(
        self,
        query: str = "",
        memory_type: str = "",
        status: str = "",
        session_key: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> list[dict[str, Any]]:
        """列表查询（用于 Dashboard）"""
        with self._lock:
            assert self._conn is not None

            conditions = []
            params: list[Any] = []

            if memory_type:
                conditions.append("memory_type = ?")
                params.append(memory_type)

            if status:
                conditions.append("status = ?")
                params.append(status)

            if session_key is not None:
                conditions.append("session_key = ?")
                params.append(session_key)

            if query:
                conditions.append("summary LIKE ?")
                params.append(f"%{query}%")

            where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""

            offset = (page - 1) * page_size
            rows = self._conn.execute(
                f"""SELECT * FROM memory_items
                   {where_clause}
                   ORDER BY created_at DESC
                   LIMIT ? OFFSET ?""",
                params + [page_size, offset],
            ).fetchall()

            result = []
            for row in rows:
                item = MemoryItem.from_row(row)
                result.append({
                    "id": item.id,
                    "memory_type": item.memory_type,
                    "summary": item.summary,
                    "reinforcement": item.reinforcement,
                    "emotional_weight": item.emotional_weight,
                    "session_key": item.session_key,
                    "source_kind": item.source_kind,
                    "confidence": item.confidence,
                    "source_trust": item.source_trust,
                    "status": item.status,
                    "created_at": item.created_at,
                    "updated_at": item.updated_at,
                    "source_ref": item.source_ref,
                })
            return result

    def count(
        self,
        memory_type: str | None = None,
        status: str = "active",
        query: str = "",
        session_key: str | None = None,
    ) -> int:
        """统计记忆数量"""
        with self._lock:
            assert self._conn is not None
            conditions = []
            params: list[Any] = []
            if memory_type:
                conditions.append("memory_type = ?")
                params.append(memory_type)
            if status:
                conditions.append("status = ?")
                params.append(status)
            if session_key is not None:
                conditions.append("session_key = ?")
                params.append(session_key)
            if query:
                conditions.append("summary LIKE ?")
                params.append(f"%{query}%")
            where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
            row = self._conn.execute(
                f"SELECT COUNT(*) as c FROM memory_items {where_clause}",
                params,
            ).fetchone()
            return row["c"] if row else 0


def _keyword_score(query: str, text: str) -> float:
    """简单关键词匹配分数（基于字符级 n-gram 重叠）"""
    q = query.lower()
    t = text.lower()
    if not q or not t:
        return 0.0

    # 完全包含
    if q in t:
        return 0.8

    # 字符级 bigram 重叠
    def _bigrams(s: str) -> set[str]:
        return {s[i:i+2] for i in range(len(s) - 1)} if len(s) >= 2 else set(s)

    q_bi = _bigrams(q)
    t_bi = _bigrams(t)
    if not q_bi:
        return 0.0
    overlap = q_bi & t_bi
    return len(overlap) / len(q_bi) * 0.6  # 关键词最高 0.6 分


def _time_decay(item: MemoryItem) -> float:
    """Conservative type-aware forgetting curve with a 50% floor."""
    half_life_days = {
        "event": 180.0,
        "procedure": 365.0,
        "preference": 730.0,
        "profile": 1095.0,
    }.get(item.memory_type, 365.0)
    raw_timestamp = item.happened_at or item.updated_at or item.created_at
    if not raw_timestamp:
        return 1.0
    try:
        timestamp = datetime.fromisoformat(raw_timestamp)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=_tz_utc.utc)
        age_days = max(
            0.0,
            (datetime.now(_tz_utc.utc) - timestamp.astimezone(_tz_utc.utc)).total_seconds()
            / 86400.0,
        )
    except (TypeError, ValueError):
        return 1.0
    return max(0.5, 0.5 ** (age_days / half_life_days))
