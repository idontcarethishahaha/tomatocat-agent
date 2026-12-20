from __future__ import annotations

import logging
import re
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, cast

from tomatocat.core.memory.engine import (
    MemoryEngine,
    MemoryEngineDescriptor,
    MemoryIngestRequest,
    MemoryIngestResult,
    MemoryQuery,
    MemoryQueryResult,
    MemoryRecord,
    MemoryMutation,
    MemoryMutationResult,
    MemoryScope,
)
from tomatocat.memory2.store import VectorMemoryStore, MemoryHit
from tomatocat.memory2.embedder import Embedder
from tomatocat.memory2.retriever import Retriever
from tomatocat.memory import MemoryEngine as FileMemoryEngine, split_emotion_tag
from tomatocat.memory_dream import MemoryDreamLoop, MemoryDreamer
from tomatocat.affection import relationship_now
from tomatocat.observe_ctx import current_turn_id

logger = logging.getLogger("plugins.default_memory")


class DefaultMemoryEngine(MemoryEngine):
    DESCRIPTOR = MemoryEngineDescriptor(
        name="default",
        capabilities=frozenset([
            "ingest.text",
            "ingest.messages",
            "retrieve.semantic",
            "retrieve.context_block",
            "manage.update",
            "manage.delete",
        ]),
    )

    def __init__(self, workspace: Path, config: Any, llm_provider: Any, event_bus: Any = None) -> None:
        self._workspace = workspace
        self._config = config
        self._llm_provider = llm_provider
        self._event_bus = event_bus
        self._init_stores()
        self._dreamer = self._create_dreamer()

    def _init_stores(self) -> None:
        db_path = self._workspace / "memory2" / "memory.db"
        self._vec_store = VectorMemoryStore(db_path, vec_dim=1024)
        dims = self._vec_store.dimension_counts()
        if dims and set(dims) != {self._vec_store.vec_dim}:
            logger.warning(
                "[memory] 记忆库存在与当前维度 %d 不一致的向量 %s，"
                "语义检索会跳过这些旧记忆；如需恢复请清空 memory_embeddings 后重建",
                self._vec_store.vec_dim,
                dims,
            )

        if self._config.memory.vector_enabled and self._config.llm_embedding.model:
            self._embedder = Embedder(
                base_url=self._config.llm_embedding.base_url,
                api_key=self._config.llm_embedding.api_key,
                model=self._config.llm_embedding.model,
            )
            self._retriever = Retriever(self._vec_store, self._embedder)
            logger.info("[memory] 向量检索器已初始化")
        else:
            self._embedder = None
            self._retriever = None
            logger.info("[memory] 向量检索器未启用")

        self._file_memory = FileMemoryEngine(
            workspace=self._workspace,
            embedding=None,
            vector_enabled=False,
        )
        logger.info("[memory] 文件记忆引擎已初始化")

    def _create_dreamer(self) -> MemoryDreamer | None:
        """整固器依赖文件记忆层与向量库；记忆关闭或未启用 dream 时返回 None。"""
        if not getattr(self._config.memory, "dream_enabled", True):
            logger.info("[dream] 记忆整固未启用")
            return None
        return MemoryDreamer(
            file_memory=self._file_memory,
            vec_store=self._vec_store,
            # 整固输出要完整重写 MEMORY.md，默认 2048 token 容易被截断成非法 JSON
            llm_call=partial(
                self._llm_provider.simple_chat, max_tokens=4096, temperature=0.2
            ),
            embedder=self._embedder,
            interval_hours=getattr(self._config.memory, "dream_interval_hours", 24),
            min_turns=getattr(self._config.memory, "dream_min_turns", 5),
        )

    async def dream(self, force: bool = False) -> dict[str, Any]:
        """手动或定时触发一次记忆整固。"""
        if self._dreamer is None:
            return {
                "status": "skipped",
                "reason": "记忆整固未启用",
                "changed": False,
                "summary": "记忆整固未启用",
            }
        result = await self._dreamer.run(force=force)
        logger.info("[dream] 整固结果: %s", result.summary_line())
        return result.to_dict()

    def create_dream_loop(self) -> MemoryDreamLoop | None:
        """后台整固循环，供应用启动时挂到事件循环。"""
        if self._dreamer is None:
            return None
        return MemoryDreamLoop(self._dreamer)

    @property
    def vec_store(self) -> VectorMemoryStore:
        """向量记忆存储（单一数据源，供记忆插件复用）"""
        return self._vec_store

    @property
    def embedder(self) -> Embedder | None:
        """embedding 客户端（未启用向量检索时为 None）"""
        return self._embedder

    async def ingest(self, request: MemoryIngestRequest) -> MemoryIngestResult:
        try:
            content = str(request.content)
            summary = content[:100]
            embedding = None
            embedding_error = ""
            if self._embedder:
                try:
                    embedding = await self._embedder.embed(content)
                except Exception as exc:
                    embedding_error = str(exc)
                    logger.warning("[memory] embedding 失败，先保存结构化记忆: %s", exc)
            memory_type = request.hints.get("memory_type", "general")
            confidence = _clamp_score(request.hints.get("confidence", 1.0))
            source_trust = _clamp_score(
                request.hints.get("source_trust", _source_trust(request.source_kind))
            )
            emotional_weight = _clamp_emotional_weight(request.hints.get("emotional_weight", 0))
            extra = dict(request.metadata)
            emotion = request.hints.get("emotion")
            if emotion:
                extra["emotion"] = str(emotion)

            item = await self._vec_store.add(
                memory_type=str(memory_type),
                summary=summary,
                embedding=embedding,
                extra=extra,
                source_ref=request.hints.get("source_ref", ""),
                happened_at=request.hints.get("happened_at") or datetime.now().astimezone().isoformat(),
                emotional_weight=emotional_weight,
                bond_snapshot=int(round(relationship_now())),
                session_key=request.scope.session_key,
                source_kind=request.source_kind,
                confidence=confidence,
                source_trust=source_trust,
            )

            if self._event_bus:
                from tomatocat.bus import MemoryWritten
                self._event_bus.enqueue(
                    MemoryWritten(
                        session_key=request.scope.session_key,
                        source_ref=request.hints.get("source_ref", "ingest"),
                        action="write",
                        memory_type=str(memory_type),
                        item_id=item.id,
                        summary=summary,
                    )
                )

            return MemoryIngestResult(
                accepted=True,
                created_ids=[item.id],
                summary=summary,
                raw={"embedding_error": embedding_error} if embedding_error else {},
            )
        except Exception as e:
            logger.error("[memory] ingest 失败: %s", e)
            return MemoryIngestResult(accepted=False, raw={"error": str(e)})

    async def query(self, request: MemoryQuery) -> MemoryQueryResult:
        if not self._retriever:
            return MemoryQueryResult(trace={"mode": "disabled"})

        try:
            hits = await self._retriever.query(
                request.text,
                intent=request.intent,
                limit=request.limit,
                session_key=request.scope.session_key,
            )

            records = []
            for hit in hits:
                records.append(MemoryRecord(
                    id=hit.item.id,
                    kind=hit.item.memory_type,
                    summary=hit.item.summary,
                    score=hit.score,
                    engine_kind="vector",
                    injected=True,
                ))

            inject_block = self._retriever.build_inject_block(hits)

            if self._event_bus:
                from tomatocat.bus import RetrievalCompleted
                self._event_bus.enqueue(
                    RetrievalCompleted(
                        session_key=request.scope.session_key,
                        query=request.text,
                        hits=[
                            {
                                "id": hit.item.id,
                                "category": hit.item.memory_type,
                                "similarity": hit.score,
                                "content": hit.item.summary,
                            }
                            for hit in hits
                        ],
                        injected_count=len(hits),
                        turn_id=current_turn_id.get(),
                    )
                )

            return MemoryQueryResult(
                text_block=inject_block,
                records=records,
                trace={"hit_count": len(hits)},
            )
        except Exception as e:
            logger.error("[memory] query 失败: %s", e)
            if self._event_bus:
                from tomatocat.bus import RetrievalCompleted
                self._event_bus.enqueue(
                    RetrievalCompleted(
                        session_key=request.scope.session_key,
                        query=request.text,
                        hits=[],
                        error=str(e),
                        turn_id=current_turn_id.get(),
                    )
                )
            return MemoryQueryResult(trace={"error": str(e)})

    async def mutate(self, request: MemoryMutation) -> MemoryMutationResult:
        if request.kind == "remember":
            ingest_result = await self.ingest(MemoryIngestRequest(
                content=request.summary,
                source_kind="manual",
                scope=request.scope,
                hints={"memory_type": request.memory_kind, "source_ref": request.source_ref},
                metadata=dict(request.metadata),
            ))
            if ingest_result.accepted:
                return MemoryMutationResult(
                    accepted=True,
                    item_id=ingest_result.created_ids[0] if ingest_result.created_ids else "",
                    actual_kind=request.memory_kind,
                )
            return MemoryMutationResult(accepted=False)

        elif request.kind == "forget":
            deleted_ids = []
            for item_id in request.ids:
                if self._vec_store.delete(
                    item_id,
                    session_key=request.scope.session_key or None,
                ):
                    deleted_ids.append(item_id)
            return MemoryMutationResult(
                accepted=bool(deleted_ids),
                affected_ids=deleted_ids,
                missing_ids=[item_id for item_id in request.ids if item_id not in deleted_ids],
                status="deleted" if deleted_ids else "not_found",
            )

        return MemoryMutationResult(accepted=False)

    def reinforce_items_batch(self, ids: list[str]) -> None:
        for item_id in ids:
            self._vec_store.reinforce(item_id)

    def describe(self) -> MemoryEngineDescriptor:
        return self.DESCRIPTOR

    def list_items_for_dashboard(
        self,
        *,
        q: str = "",
        memory_type: str = "",
        status: str = "",
        session_key: str | None = None,
        page: int = 1,
        page_size: int = 50,
        sort_by: str = "created_at",
        sort_order: str = "desc",
    ) -> tuple[list[dict[str, object]], int]:
        items = self._vec_store.list_items(
            query=q,
            memory_type=memory_type,
            status=status,
            session_key=session_key,
            page=page,
            page_size=page_size,
        )
        total = self._vec_store.count(
            memory_type or None,
            status=status,
            query=q,
            session_key=session_key,
        )
        return items, total

    def delete_item(self, item_id: str) -> bool:
        return self._vec_store.delete(item_id)

    def list_memory_versions(self) -> list[str]:
        return self._file_memory.list_memory_versions()

    def restore_memory_version(self, version_name: str) -> bool:
        return self._file_memory.restore_memory_version(version_name)

    async def consolidate(self) -> bool:
        try:
            result = await self._file_memory.consolidate(
                llm_call=self._llm_provider.simple_chat
            )
            return result
        except Exception as e:
            logger.error("[memory] 整合失败: %s", e)
            return False

    def get_context_block(self) -> str:
        return self._file_memory.get_context_block()

    def add_journal_entry(self, content: str, date: str | None = None) -> Path:
        return self._file_memory.add_journal_entry(content, date)

    async def extract_and_pending(
        self,
        user_text: str,
        assistant_text: str,
        llm_call,
        scope: MemoryScope | None = None,
    ) -> str | None:
        extracted = await self._file_memory.extract_and_pending(
            user_text,
            assistant_text,
            llm_call,
        )
        if not extracted:
            return None

        active_scope = scope or MemoryScope()
        for summary, emotion, emotional_weight in _parse_extracted_memories(extracted):
            await self.ingest(MemoryIngestRequest(
                content=summary,
                source_kind="conversation_extract",
                scope=active_scope,
                hints={
                    "memory_type": _infer_memory_type(summary),
                    "source_ref": "post_conversation",
                    "confidence": 0.75,
                    "source_trust": 0.8,
                    "emotion": emotion,
                    "emotional_weight": emotional_weight,
                },
                metadata={
                    "channel": active_scope.channel,
                    "chat_id": active_scope.chat_id,
                },
            ))
        return extracted

    def tick_conversation(self) -> bool:
        return self._file_memory.tick_conversation()

    def reset_conversation_counter(self) -> None:
        self._file_memory.reset_conversation_counter()

    async def close(self) -> None:
        self._vec_store.close()
        if self._embedder is not None:
            await self._embedder.close()


def _clamp_score(value: object) -> float:
    try:
        return max(0.0, min(float(value), 1.0))
    except (TypeError, ValueError):
        return 1.0


def _clamp_emotional_weight(value: object) -> int:
    """情绪强度按 0-10 收敛，0 表示无标注。"""
    try:
        return max(0, min(int(value), 10))
    except (TypeError, ValueError):
        return 0


def _source_trust(source_kind: str) -> float:
    return {
        "manual": 1.0,
        "conversation_extract": 0.8,
        "import": 0.7,
    }.get(source_kind, 0.75)


_MAX_EXTRACTED_PER_TURN = 6

# 记忆的主语应指向用户；没有用户指向的条目多半是助手介绍的公共知识
_USER_MARKERS = (
    "用户", "我", "你", "喜欢", "讨厌", "偏好", "习惯",
    "正在", "计划", "想要", "住", "工作", "养", "玩",
)


def _parse_extracted_memories(text: str) -> list[tuple[str, str, int]]:
    """解析提取结果，返回 (摘要, 情绪标签, 情绪强度) 列表。"""
    memories: list[tuple[str, str, int]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        else:
            line = re.sub(r"^\d+[.、)]\s*", "", line)
        if not line or line == "无" or line.startswith("#"):
            continue
        memories.append(split_emotion_tag(line))
    # 护栏：模型有时会把助手介绍的作品/知识当作记忆，这类句子没有用户指向
    filtered = [
        (summary, emotion, intensity)
        for summary, emotion, intensity in memories
        if any(tok in summary for tok in _USER_MARKERS)
    ]
    if len(filtered) != len(memories):
        logger.debug("[memory] 丢弃 %d 条无用户指向的记忆", len(memories) - len(filtered))
    # 同一摘要只保留一条，情绪强度取最大值
    merged: dict[str, tuple[int, str]] = {}
    for summary, emotion, intensity in filtered:
        if summary not in merged or intensity > merged[summary][0]:
            merged[summary] = (intensity, emotion)
    items = [(summary, emotion, intensity) for summary, (intensity, emotion) in merged.items()]
    # 护栏：模型偶尔把一串并列项逐条列出（如 20 个书名），
    # 超出上限的部分合并为一条，避免一条消息写进几十条记忆。
    if len(items) > _MAX_EXTRACTED_PER_TURN:
        overflow = items[_MAX_EXTRACTED_PER_TURN - 1:]
        items = items[: _MAX_EXTRACTED_PER_TURN - 1]
        merged_emotion, merged_intensity = max(
            ((emotion, intensity) for _, emotion, intensity in overflow),
            key=lambda pair: pair[1],
        )
        items.append(("；".join(summary for summary, _, _ in overflow), merged_emotion, merged_intensity))
    return items


def _infer_memory_type(summary: str) -> str:
    lowered = summary.lower()
    if any(
        token in lowered
        for token in (
            "喜欢", "偏好", "习惯", "不喜欢", "讨厌", "爱看", "爱玩", "常玩",
            "prefer", "like", "enjoy",
        )
    ):
        return "preference"
    if any(token in lowered for token in ("步骤", "流程", "方法", "procedure")):
        return "procedure"
    if any(token in lowered for token in ("发生", "去了", "完成", "event", "visited")):
        return "event"
    return "profile"
