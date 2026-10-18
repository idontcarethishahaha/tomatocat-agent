"""可选的 Langfuse 上报 sink。

启用条件：环境变量 LANGFUSE_PUBLIC_KEY 与 LANGFUSE_SECRET_KEY 同时存在。
SDK 原生读取 LANGFUSE_* 环境变量（含 LANGFUSE_BASE_URL、LANGFUSE_SAMPLE_RATE），
本文件只负责：构造 maskers、把 TurnTrace 映射为一次 trace 上报。
任何失败只记日志，绝不影响主流程。
"""
from __future__ import annotations

import logging
import os
import re

logger = logging.getLogger("observe.langfuse")

# 内置默认脱敏规则（总是生效）
_DEFAULT_MASK_PATTERNS = [
    r"sk-[A-Za-z0-9]{8,}",   # API key
    r"\b1[3-9]\d{9}\b",      # 中国大陆手机号
]


def build_maskers(extra_patterns: list[str]) -> list[re.Pattern[str]]:
    maskers = [re.compile(p) for p in extra_patterns if p]
    maskers.extend(re.compile(p) for p in _DEFAULT_MASK_PATTERNS)
    return maskers


def mask_text(text: str | None, maskers: list[re.Pattern[str]]) -> str | None:
    if not text:
        return text
    for m in maskers:
        text = m.sub("[masked]", text)
    return text


class LangfuseSink:
    def __init__(self) -> None:
        from langfuse import get_client

        self._lf = get_client()
        extra = os.getenv("LANGFUSE_MASK_PATTERNS", "").split(",")
        self._maskers = build_maskers(extra)

    def emit_turn(self, t) -> None:
        """把一条 TurnTrace 上报为一个 langfuse trace（同步、快、吞异常）。"""
        try:
            with self._lf.start_as_current_observation(as_type="span", name="agent-turn") as turn:
                turn.update(
                    input=mask_text(getattr(t, "user_msg", None), self._maskers),
                    output=mask_text(getattr(t, "llm_output", None), self._maskers),
                    metadata={
                        "turn_id": getattr(t, "turn_id", None),
                        "tool_calls": getattr(t, "tool_calls", []),
                        "react_iteration_count": getattr(t, "react_iteration_count", None),
                        "meme_tag": getattr(t, "meme_tag", None),
                    },
                )
                input_tokens = getattr(t, "react_input_sum_tokens", None) or 0
                with self._lf.start_as_current_observation(
                    as_type="generation", name="react-loop"
                ) as gen:
                    gen.update(
                        input=mask_text(getattr(t, "user_msg", None), self._maskers),
                        output=mask_text(getattr(t, "llm_output", None), self._maskers),
                        usage_details={
                            "input": input_tokens,
                            "output": 0,
                            "total": input_tokens,
                        },
                    )
        except Exception:
            logger.exception("langfuse emit_turn 失败（不影响主流程）")

    def flush(self) -> None:
        try:
            self._lf.flush()
        except Exception:
            logger.exception("langfuse flush 失败")
