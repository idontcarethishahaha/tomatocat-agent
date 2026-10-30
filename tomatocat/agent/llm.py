"""LLM Provider - OpenAI 兼容格式，支持流式输出"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx
from openai import AsyncOpenAI

logger = logging.getLogger(__name__)

# 国内 API 域名直连，不走代理
_DOMESTIC_API_HOSTS = {"open.bigmodel.cn", "api.minimax.chat", "dashscope.aliyuncs.com"}


def _should_bypass_proxy(base_url: str) -> bool:
    """判断 base_url 是否为国内 API，应该直连不走代理"""
    if not base_url:
        return False
    try:
        from urllib.parse import urlparse
        host = urlparse(base_url).hostname or ""
        return any(h in host for h in _DOMESTIC_API_HOSTS)
    except Exception:
        return False

_StreamDelta = dict[str, str]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    # 参数解析失败时记录原因；非空表示本次调用不可执行
    arguments_error: str | None = None


@dataclass
class LLMResponse:
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    thinking: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_prompt_tokens: int = 0
    cache_hit_tokens: int = 0


def _extract_usage(usage: object) -> tuple[int, int, int]:
    """从 OpenAI 兼容 usage 对象提取 (prompt_tokens, completion_tokens, cache_hit_tokens)。

    cached_tokens 来自 prompt_tokens_details，部分供应商不返回，缺省 0。
    """
    if usage is None:
        return 0, 0, 0
    prompt = getattr(usage, "prompt_tokens", 0) or 0
    completion = getattr(usage, "completion_tokens", 0) or 0
    details = getattr(usage, "prompt_tokens_details", None)
    cached = getattr(details, "cached_tokens", 0) or 0
    return prompt, completion, cached


class LLMProvider:
    """OpenAI 兼容 LLM 提供者，支持流式输出"""

    def __init__(
        self,
        model: str,
        api_key: str,
        base_url: str = "",
        enable_thinking: bool = False,
    ) -> None:
        self.model = model
        self.api_key = api_key or "placeholder"
        self.base_url = base_url
        self.enable_thinking = enable_thinking
        self._valid = bool(api_key and api_key.strip() and api_key != "placeholder")

        client_kwargs: dict[str, Any] = {
            "api_key": self.api_key,
            "timeout": 120.0,        # 请求超时 120 秒
            "max_retries": 2,         # 最多重试 2 次
        }
        if base_url:
            client_kwargs["base_url"] = base_url

        client_kwargs["http_client"] = httpx.AsyncClient(
            timeout=httpx.Timeout(120.0, connect=30.0),
            trust_env=False,
        )
        if _should_bypass_proxy(base_url):
            logger.info("[llm] %s 为国内 API，已绕过代理直连", base_url)

        self._client = AsyncOpenAI(**client_kwargs)

    def _check_valid(self) -> None:
        if not self._valid:
            raise ValueError("LLM API key 未配置，请在 config.toml 中设置 llm.main.api_key")

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 8192,
        temperature: float = 0.7,
        on_delta: Callable[[_StreamDelta], Awaitable[None]] | None = None,
    ) -> LLMResponse:
        self._check_valid()
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        if self.enable_thinking:
            kwargs["extra_body"] = {"enable_thinking": True}

        if on_delta is not None:
            return await self._chat_streaming(kwargs, on_delta)

        return await self._chat_non_streaming(kwargs)

    async def _chat_non_streaming(self, kwargs: dict[str, Any]) -> LLMResponse:
        try:
            response = await self._client.chat.completions.create(**kwargs)
        except Exception as e:
            logger.error("LLM 调用失败: %s", e)
            raise

        choice = response.choices[0]
        message = choice.message

        content = message.content
        thinking = None

        reasoning_content = getattr(message, "reasoning_content", None)
        if reasoning_content:
            thinking = str(reasoning_content)

        tool_calls: list[ToolCall] = []
        if message.tool_calls:
            for tc in message.tool_calls:
                arguments_error = None
                try:
                    raw_arguments = tc.function.arguments
                    if isinstance(raw_arguments, dict):
                        args = raw_arguments
                    elif raw_arguments:
                        args = json.loads(raw_arguments)
                    else:
                        args = {}
                    if not isinstance(args, dict):
                        arguments_error = (
                            f"参数不是 JSON 对象（实际为 {type(args).__name__}）"
                        )
                        args = {}
                except (json.JSONDecodeError, TypeError) as exc:
                    args = {}
                    arguments_error = f"参数解析失败: {exc}"
                    logger.warning("工具调用参数解析失败: %s", tc.function.arguments)
                tool_calls.append(ToolCall(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=args,
                    arguments_error=arguments_error,
                ))

        prompt, completion, cached = _extract_usage(response.usage)
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            thinking=thinking,
            prompt_tokens=prompt,
            completion_tokens=completion,
            cache_prompt_tokens=prompt,
            cache_hit_tokens=cached,
        )

    async def _chat_streaming(self, kwargs: dict[str, Any], on_delta: Callable[[_StreamDelta], Awaitable[None]]) -> LLMResponse:
        kwargs["stream"] = True
        stream_options = kwargs.get("stream_options", {})
        stream_options["include_usage"] = True
        kwargs["stream_options"] = stream_options

        try:
            stream = await self._client.chat.completions.create(**kwargs)
        except Exception as e:
            logger.error("LLM 流式调用失败: %s", e)
            raise

        final_usage: object | None = None
        content_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_call_chunks: dict[int, dict[str, str]] = {}
        tool_call_seen = False

        async for chunk in stream:
            chunk_usage = getattr(chunk, "usage", None)
            if chunk_usage is not None:
                final_usage = chunk_usage
            choices = getattr(chunk, "choices", []) or []
            if not choices:
                continue

            choice = choices[0]
            delta = getattr(choice, "delta", None)
            if delta is None:
                continue

            reasoning_piece = getattr(delta, "reasoning_content", None)
            if isinstance(reasoning_piece, str) and reasoning_piece:
                thinking_parts.append(reasoning_piece)
                if not tool_call_seen:
                    await on_delta({"thinking_delta": reasoning_piece})

            content_piece = getattr(delta, "content", None)
            if isinstance(content_piece, str) and content_piece:
                content_parts.append(content_piece)
                if not tool_call_seen:
                    await on_delta({"content_delta": content_piece})

            delta_tool_calls = getattr(delta, "tool_calls", None) or []
            for tc in delta_tool_calls:
                tool_call_seen = True
                chunk_index = int(tc.index)
                slot = tool_call_chunks.setdefault(chunk_index, {})
                tc_id = getattr(tc.id, "id", "") if tc.id else ""
                tc_name = getattr(tc.function, "name", "") if tc.function else ""
                tc_args = getattr(tc.function, "arguments", "") if tc.function else ""
                if tc_id:
                    slot["id"] = slot.get("id", "") + tc_id
                if tc_name:
                    slot["name"] = slot.get("name", "") + tc_name
                if tc_args:
                    slot["arguments"] = slot.get("arguments", "") + tc_args

        tool_calls: list[ToolCall] = []
        for idx in sorted(tool_call_chunks):
            item = tool_call_chunks[idx]
            raw_args = item.get("arguments", "") or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {}
                logger.warning("工具调用参数解析失败: %s", raw_args)
            tool_calls.append(ToolCall(
                id=item.get("id", ""),
                name=item.get("name", ""),
                arguments=args,
            ))

        content = "".join(content_parts).strip() or None
        thinking = "".join(thinking_parts).strip() or None

        prompt, completion, cached = _extract_usage(final_usage)
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            thinking=thinking,
            prompt_tokens=prompt,
            completion_tokens=completion,
            cache_prompt_tokens=prompt,
            cache_hit_tokens=cached,
        )

    async def simple_chat(
        self,
        prompt: str,
        max_tokens: int = 2048,
        temperature: float = 0.7,
    ) -> str:
        self._check_valid()
        messages = [{"role": "user", "content": prompt}]
        try:
            response = await self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            content = response.choices[0].message.content or ""
            return content
        except Exception as e:
            logger.error("LLM simple_chat 失败: %s", e)
            return f"调用失败: {e}"
