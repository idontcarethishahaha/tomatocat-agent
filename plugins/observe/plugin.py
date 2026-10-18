from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Mapping
from contextlib import suppress
from typing import Protocol, cast, runtime_checkable

from tomatocat.bus import TurnCommitted, MemoryWritten, RetrievalCompleted
from tomatocat.plugins import Plugin

logger = logging.getLogger("plugin.observe")


@runtime_checkable
class _ObserveWriter(Protocol):
    def emit(self, event: object) -> None: ...


class ObservePlugin(Plugin):
    name = "observe"

    def __init__(self) -> None:
        self._writer = None
        self._writer_task = None
        self._retention_task = None
        self._collector = None
        self._lf_sink = None

    async def initialize(self) -> None:
        workspace = self.context.workspace
        if workspace is None:
            logger.warning("observe 插件缺少 workspace，跳过加载")
            return

        from plugins.observe.collector import GlobalErrorCollector
        from plugins.observe.retention import run_retention_if_needed
        from plugins.observe.writer import TraceWriter

        self._writer = TraceWriter(workspace / "observe" / "observe.db")
        self._writer_task = asyncio.create_task(
            self._writer.run(),
            name="observe_writer",
        )
        self._retention_task = asyncio.create_task(
            run_retention_if_needed(workspace / "observe" / "observe.db"),
            name="observe_retention",
        )
        self._collector = GlobalErrorCollector(self._writer)
        self._collector.install()
        self.context.event_bus.on(TurnCommitted, self._observe_turn_committed)
        self.context.event_bus.on(RetrievalCompleted, self._observe_retrieval)
        self.context.event_bus.on(MemoryWritten, self._observe_memory_written)

        if os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"):
            try:
                from plugins.observe.langfuse_sink import LangfuseSink

                self._lf_sink = LangfuseSink()
                logger.info("[observe] langfuse sink 已启用")
            except Exception:
                logger.warning("[observe] langfuse sink 初始化失败，跳过上报", exc_info=True)

    async def terminate(self) -> None:
        collector = getattr(self, "_collector", None)
        if collector is not None:
            await collector.uninstall()
        sink = getattr(self, "_lf_sink", None)
        if sink is not None:
            sink.flush()
        writer = getattr(self, "_writer", None)
        if writer is not None:
            # 退出前把队列写完，避免丢掉最后一批（往往是崩溃现场）
            with suppress(Exception, asyncio.TimeoutError):
                await asyncio.wait_for(writer.drain(), timeout=5.0)
        for task in (
            getattr(self, "_retention_task", None),
            getattr(self, "_writer_task", None),
        ):
            if task is None:
                continue
            _ = task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def _observe_turn_committed(self, event: TurnCommitted) -> None:
        writer = getattr(self, "_writer", None)
        if not isinstance(writer, _ObserveWriter):
            return
        trace = _build_turn_trace(event)
        writer.emit(trace)
        sink = getattr(self, "_lf_sink", None)
        if sink is not None:
            sink.emit_turn(trace)
        logger.info(
            "[observe] turn_trace 已入队 session=%s tool_calls=%d",
            event.session_key,
            len(event.tool_calls or []),
        )

    def _observe_retrieval(self, event: RetrievalCompleted) -> None:
        writer = getattr(self, "_writer", None)
        if not isinstance(writer, _ObserveWriter):
            return
        writer.emit(_to_rag_query_log(event))

    def _observe_memory_written(self, event: MemoryWritten) -> None:
        writer = getattr(self, "_writer", None)
        if not isinstance(writer, _ObserveWriter):
            return
        writer.emit(_to_memory_write_trace(event))


def _build_turn_trace(event) -> "TurnTraceEvent":
    from plugins.observe.events import TurnTrace as TurnTraceEvent

    return TurnTraceEvent(
        source="agent",
        session_key=event.session_key,
        user_msg=event.input_message,
        llm_output=event.assistant_response,
        raw_llm_output=None,
        meme_tag=event.meme_tag,
        meme_media_count=None,
        tool_calls=list(event.tool_calls or []),
        tool_chain_json=None,
        history_window=None,
        history_messages=event.history_messages,
        history_chars=event.history_chars,
        history_tokens=None,
        prompt_tokens=event.prompt_tokens,
        next_turn_baseline_tokens=None,
        react_iteration_count=event.react_iteration_count,
        react_input_sum_tokens=event.react_input_sum_tokens,
        react_input_peak_tokens=event.react_input_peak_tokens,
        react_final_input_tokens=event.react_final_input_tokens,
        react_cache_prompt_tokens=event.react_cache_prompt_tokens,
        react_cache_hit_tokens=event.react_cache_hit_tokens,
        turn_id=event.turn_id,
    )


def _to_rag_query_log(event: RetrievalCompleted):
    from plugins.observe.events import RagHitLog, RagQueryLog

    return RagQueryLog(
        caller="passive",
        session_key=event.session_key,
        query=event.query,
        orig_query=event.orig_query,
        aux_queries=list(event.aux_queries),
        hits=[
            RagHitLog(
                item_id=hit.get("id", ""),
                memory_type=hit.get("category", "general"),
                score=hit.get("similarity", 0.0),
                summary=hit.get("content", "")[:120],
                injected=True,
                confidence_label="",
                forced=False,
            )
            for hit in event.hits
        ],
        injected_count=event.injected_count,
        route_decision=event.route_decision,
        error=event.error,
        turn_id=getattr(event, "turn_id", None),
    )


def _to_memory_write_trace(event: MemoryWritten):
    from plugins.observe.events import MemoryWriteTrace

    return MemoryWriteTrace(
        session_key=event.session_key,
        source_ref=event.source_ref,
        action=event.action,
        memory_type=event.memory_type,
        item_id=event.item_id,
        summary=event.summary,
        superseded_ids=list(event.superseded_ids),
        error=event.error,
        turn_id=getattr(event, "turn_id", None),
    )