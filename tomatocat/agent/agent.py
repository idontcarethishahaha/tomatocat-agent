"""番茄猫 Agent 核心循环（流式）"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import re
import uuid
from datetime import datetime, timedelta, timezone as _tz_utc
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..config import Config
from ..bus import EventBus, InboundMessage, OutboundMessage, TurnStartEvent, TurnEndEvent, TurnCommitted, RetrievalCompleted
from ..observe_ctx import current_turn_id
from ..session import SessionManager
from ..plugins.manager import PluginManager
from ..lifecycle import (
    BeforeTurnCtx,
    BeforeReasoningCtx,
    BeforeStepCtx,
    PromptRenderCtx,
    AfterStepCtx,
    AfterReasoningCtx,
    AfterTurnCtx,
)
from ..core.memory.engine import MemoryQuery, MemoryScope
from .llm import LLMProvider, LLMResponse, ToolCall

logger = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None


_VL_MAX_FILE_BYTES = 20 * 1024 * 1024
_VL_MAX_DATA_URI_BYTES = 8 * 1024 * 1024
_VL_MAX_EDGE = 4096

# 日记每侧（用户 / 回复）保留的字符数：日记只记浓缩摘要，不存全文
_JOURNAL_MAX_CHARS = 200


# These messages are unambiguously conversational and do not benefit from
# semantic memory retrieval. Keep this check local and conservative: anything
# that is not an exact/near-exact match falls through to the normal pipeline.
_SIMPLE_REPLY_RE = re.compile(
    r"^(hi|hello|hey|你好|嗨|哈喽|早上好|下午好|晚上好|晚安|谢谢|感谢|好的|收到|ok|okay)"
    r"[!！。,.，？?~～\s]*$",
    re.IGNORECASE,
)
_MEMORY_HINTS = (
    "记得", "上次", "之前", "刚才", "我的计划", "我的偏好", "我喜欢",
    "我不喜欢", "提醒我", "继续", "按照我们", "我的生日", "我叫什么",
    "你还记得我",
)
_TOOL_INTENT_HINTS = (
    "搜索", "查找", "查询", "天气", "网页", "网址", "文件", "目录", "运行",
    "命令", "执行", "提醒", "定时", "番茄钟", "论文", "下载", "计算",
)
_NO_TOOL_DESKTOP_RE = re.compile(
    r"(聊聊天|陪我聊|讲个笑话|说个笑话|你好吗|你怎么样|无聊|开心|难过|晚安)",
    re.IGNORECASE,
)


def _is_simple_message(text: str) -> bool:
    """Return True only for short, deterministic conversational messages."""
    normalized = re.sub(r"\s+", "", text).strip()
    return len(normalized) <= 20 and bool(_SIMPLE_REPLY_RE.fullmatch(normalized))


def _simple_reply(text: str) -> str:
    normalized = re.sub(r"[!！。,.，？?~～\s]+", "", text).lower()
    if normalized in {"hello", "hi", "hey", "你好", "嗨", "哈喽"}:
        return "喵~ 你好呀！"
    if normalized in {"ok", "okay", "好的", "收到"}:
        return "好哒，收到喵~"
    if normalized in {"谢谢", "感谢"}:
        return "不客气喵~"
    if normalized == "晚安":
        return "晚安喵，做个好梦~"
    if normalized in {"早上好", "下午好", "晚上好"}:
        return f"{normalized}呀，喵~"
    return "喵~ 我在呢！"


def _should_search_memory(text: str) -> bool:
    """Conservative memory routing; uncertain messages still search memory."""
    normalized = re.sub(r"\s+", "", text).strip()
    if any(hint in normalized for hint in _MEMORY_HINTS):
        return True
    return not _is_simple_message(normalized)


def _tools_for_message(all_tools: list[dict[str, Any]], text: str, channel: str) -> list[dict[str, Any]]:
    """Avoid sending a large tool schema for ordinary desktop conversation."""
    if channel != "desktop":
        return all_tools
    normalized = re.sub(r"\s+", "", text)
    if any(hint in normalized for hint in _TOOL_INTENT_HINTS):
        return all_tools
    if _NO_TOOL_DESKTOP_RE.search(normalized):
        return []
    # Unknown wording must retain capabilities; correctness takes precedence
    # over the small prompt saving from removing tool schemas.
    return all_tools


# ── 工具懒加载（tool_search） ──────────────────────────────
# 参考 akashic-agent 的 deferred 工具设计：常驻只注入少量工具，
# 其余工具由模型通过 tool_search 按需解锁，解锁后同会话内一直可见。
_TOOL_SEARCH_NAME = "tool_search"
_DEFAULT_ALWAYS_ON = (
    "memory_search",
    "memory_add",
    "memory_list",
    "recall_memory",
    "memorize",
)


def _tool_search_schema(deferred: list[str]) -> dict[str, Any]:
    hint = "、".join(deferred)
    return {
        "type": "function",
        "function": {
            "name": _TOOL_SEARCH_NAME,
            "description": (
                "按需解锁工具。用关键词搜索，或用 select:工具名1,工具名2 精确加载；"
                "解锁后同一会话内可直接调用。当前未加载的工具：" + (hint or "无")
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "关键词，或 select:read_file,shell 形式的精确选择",
                    }
                },
                "required": ["query"],
            },
        },
    }


def _detect_image_mime_from_header(head: bytes) -> str | None:
    """从文件头检测图片格式，比依赖扩展名更可靠。"""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head.startswith(b"BM"):
        return "image/bmp"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _encode_image_base64(image_path: str | Path) -> dict[str, Any] | None:
    """将本地图片转为 OpenAI 兼容的 image_url 格式（base64 data URL）。

    参考 tomatocat 的 vision.py，通过文件头检测格式，支持图片验证、缩放和压缩。
    """
    p = Path(image_path)
    if not p.is_file():
        logger.warning("[agent] 图片文件不存在: %s", p)
        return None

    file_size = p.stat().st_size
    if file_size > _VL_MAX_FILE_BYTES:
        logger.warning(
            "[agent] 图片文件过大（%dMB），上限为 %dMB",
            file_size // (1024 * 1024),
            _VL_MAX_FILE_BYTES // (1024 * 1024),
        )
        return None

    raw = p.read_bytes()
    mime = _detect_image_mime_from_header(raw[:4096])
    if not mime:
        logger.warning("[agent] 无法识别的图片格式: %s", p.name)
        return None

    try:
        from PIL import Image, ImageOps
    except ModuleNotFoundError:
        if mime not in ("image/jpeg", "image/png"):
            logger.warning(
                "[agent] 未安装 Pillow，不支持 %s 格式（仅支持 JPG/PNG），跳过: %s",
                mime,
                p.name,
            )
            return None
        try:
            b64 = base64.b64encode(raw).decode("ascii")
            if len(b64) <= _VL_MAX_DATA_URI_BYTES:
                logger.debug("[agent] 图片编码成功(无Pillow)，大小 %dKB", len(b64) // 1024)
                return {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                }
            else:
                logger.warning("[agent] 图片编码后过大，需要 Pillow 进行压缩")
                return None
        except Exception as e:
            logger.warning("[agent] 图片编码失败 %s: %s", p.name, e)
            return None

    try:
        with Image.open(p) as img:
            img.verify()
    except Exception as e:
        logger.warning("[agent] 图片文件损坏或无法解码: %s", e)
        return None

    try:
        with Image.open(p) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode not in ("RGB", "L"):
                canvas = Image.new("RGB", img.size, (255, 255, 255))
                alpha = img.getchannel("A") if "A" in img.getbands() else None
                canvas.paste(img.convert("RGB"), mask=alpha)
                img = canvas
            elif img.mode == "L":
                img = img.convert("RGB")

            raw_b64_len = len(base64.b64encode(raw).decode())
            if max(img.size) > _VL_MAX_EDGE or raw_b64_len > _VL_MAX_DATA_URI_BYTES:
                img.thumbnail((_VL_MAX_EDGE, _VL_MAX_EDGE))

            if raw_b64_len <= _VL_MAX_DATA_URI_BYTES and max(img.size) <= _VL_MAX_EDGE:
                import io

                buf = io.BytesIO()
                if mime == "image/jpeg":
                    img.save(buf, format="JPEG", quality=95, optimize=True)
                    clean_mime = "image/jpeg"
                else:
                    img.save(buf, format="PNG", optimize=True)
                    clean_mime = "image/png"
                clean_b64 = base64.b64encode(buf.getvalue()).decode()
                if len(clean_b64) <= _VL_MAX_DATA_URI_BYTES:
                    logger.debug("[agent] 图片编码成功，大小 %dKB", len(clean_b64) // 1024)
                    return {
                        "type": "image_url",
                        "image_url": {"url": f"data:{clean_mime};base64,{clean_b64}", "detail": "high"},
                    }

            import io

            best: bytes | None = None
            for quality in (85, 75, 65, 55, 45):
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=quality, optimize=True)
                candidate = buf.getvalue()
                candidate_b64 = base64.b64encode(candidate).decode()
                best = candidate
                if len(candidate_b64) <= _VL_MAX_DATA_URI_BYTES:
                    logger.debug("[agent] 图片压缩成功，质量 %d，大小 %dKB", quality, len(candidate_b64) // 1024)
                    return {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{candidate_b64}", "detail": "high"},
                    }

            if best is None:
                logger.warning("[agent] 图片压缩失败")
                return None
            best_b64 = base64.b64encode(best).decode()
            logger.warning(
                "[agent] 图片压缩后仍然过大（%dMB base64），上限为 %dMB",
                len(best_b64) // (1024 * 1024),
                _VL_MAX_DATA_URI_BYTES // (1024 * 1024),
            )
            return None

    except Exception as e:
        logger.warning("[agent] 图片处理失败 %s: %s", p.name, e)
        return None


def _weekday_cn(dt: datetime) -> str:
    days = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    return days[dt.weekday()]


def build_current_session_prompt(channel: str, chat_id: str) -> str:
    """构建当前会话信息提示，让 AI 知道当前渠道和会话 ID"""
    return f"\n\n## 当前会话\n渠道: {channel}\n会话 ID: {chat_id}"


def resolve_session_chat_id(session_key: str, channel: str) -> str:
    """从 session_key 还原可发送的 chat_id。

    telegram:123 → 123；web:client:conv → client；scheduler:job → ""（没有真实目标）。
    直接把 session_key 当 chat_id 传给定时任务，会生成 telegram:scheduler:xxx 这类无效目标。
    """
    head, _, rest = session_key.partition(":")
    if head != channel or not rest:
        return ""
    if channel == "web":
        return rest.split(":", 1)[0]
    return rest


def build_message_time_envelope(
    message_time: datetime,
    timezone_name: str = "Asia/Shanghai",
) -> str:
    """构建消息时间信封，附加在用户消息前。"""
    if ZoneInfo:
        try:
            tzinfo = ZoneInfo(timezone_name)
        except Exception:
            tzinfo = _tz_utc(timedelta(hours=8))
    else:
        tzinfo = _tz_utc(timedelta(hours=8))

    if message_time.tzinfo is None:
        message_time = message_time.replace(tzinfo=tzinfo)
    else:
        message_time = message_time.astimezone(tzinfo)

    yesterday = message_time - timedelta(days=1)
    tomorrow = message_time + timedelta(days=1)
    day_after_tomorrow = message_time + timedelta(days=2)

    return (
        f"[当前消息时间: {message_time.strftime('%Y-%m-%d %H:%M:%S %Z')} | "
        f"request_time={message_time.isoformat()} | "
        f"今天={message_time.strftime('%Y-%m-%d')}（{_weekday_cn(message_time)}） | "
        f"昨天={yesterday.strftime('%Y-%m-%d')}（{_weekday_cn(yesterday)}） | "
        f"明天={tomorrow.strftime('%Y-%m-%d')}（{_weekday_cn(tomorrow)}） | "
        f"后天={day_after_tomorrow.strftime('%Y-%m-%d')}（{_weekday_cn(day_after_tomorrow)}） | "
        f"weekday={message_time.strftime('%A')} | "
        f"相对时间以此为准]\n"
    )


StreamDeltaFn = Callable[[str, str, str, dict[str, Any]], Awaitable[None]]


class TomatoCatAgent:
    """番茄猫核心 Agent（流式输出）"""

    def __init__(
        self,
        config: Config,
        workspace: Path,
        event_bus: EventBus,
        session_manager: SessionManager,
        plugin_manager: PluginManager,
        memory: Any = None,
        meme_service: Any = None,
        skills_loader: Any = None,
    ) -> None:
        self.config = config
        self.workspace = workspace
        self.event_bus = event_bus
        self.session_manager = session_manager
        self.plugin_manager = plugin_manager
        self.memory = memory
        self.meme_service = meme_service
        self.skills_loader = skills_loader

        self.llm = LLMProvider(
            model=config.llm_main.model,
            api_key=config.llm_main.api_key,
            base_url=config.llm_main.base_url,
            enable_thinking=config.llm_main.enable_thinking,
        )

        self._fast_llm = LLMProvider(
            model=config.llm_fast.model,
            api_key=config.llm_fast.api_key,
            base_url=config.llm_fast.base_url,
        )

        self._vl_llm: LLMProvider | None = None
        if config.llm_vl.model:
            self._vl_llm = LLMProvider(
                model=config.llm_vl.model,
                api_key=config.llm_vl.api_key,
                base_url=config.llm_vl.base_url,
                enable_thinking=config.llm_main.enable_thinking,
            )
            logger.info(f"[agent] 视觉模型已加载: {config.llm_vl.model}")

        self._system_prompt = config.agent.system_prompt

        # ===== 安全防护插件 =====
        # tool_loop_guard: 工具循环防护
        self._tool_call_history: dict[str, list[dict[str, Any]]] = {}
        self._tool_loop_threshold = 3
        self._session_locks: dict[str, asyncio.Lock] = {}
        # 懒加载模式下，每个会话已解锁的工具名
        self._unlocked_tools: dict[str, set[str]] = {}

        # context_pressure: 上下文压力管理
        self._context_token_limit = 12000  # Token 上限阈值
        self._context_warning_threshold = 8000  # 警告阈值

    def _lazy_tools_enabled(self) -> bool:
        return bool(getattr(self.config.agent, "lazy_tool_loading", False))

    def _always_on_tools(self) -> set[str]:
        configured = getattr(self.config.agent, "always_on_tools", None)
        return set(configured) if configured else set(_DEFAULT_ALWAYS_ON)

    def _select_tools(self, session_key: str, all_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """懒加载模式下，只返回常驻工具 + 已解锁工具 + tool_search。"""
        if not self._lazy_tools_enabled():
            return all_tools
        allowed = self._always_on_tools() | self._unlocked_tools.get(session_key, set())
        selected = [
            tool for tool in all_tools
            if tool.get("function", {}).get("name") in allowed
        ]
        deferred = sorted(
            tool["function"]["name"]
            for tool in all_tools
            if tool.get("function", {}).get("name") not in allowed
        )
        if deferred:
            selected.append(_tool_search_schema(deferred))
        logger.debug(
            "[agent] 懒加载注入 %d/%d 个工具（已解锁 %d）",
            len(selected), len(all_tools), len(self._unlocked_tools.get(session_key, ())),
        )
        return selected

    def _run_tool_search(self, session_key: str, arguments: dict[str, Any]) -> str:
        """执行 tool_search：按关键词或 select: 精确解锁工具。"""
        query = str(arguments.get("query") or "").strip()
        if not query:
            return '用法：tool_search(query="关键词") 或 tool_search(query="select:工具名1,工具名2")'

        catalog = {
            tool["function"]["name"]: tool["function"].get("description", "")
            for tool in self.plugin_manager.get_all_tools()
            if tool.get("function", {}).get("name") != _TOOL_SEARCH_NAME
        }
        unlocked = self._unlocked_tools.setdefault(session_key, set())

        if query.lower().startswith("select:"):
            requested = [
                name.strip()
                for name in re.split(r"[,，]", query[7:])
                if name.strip()
            ]
            matched = [name for name in requested if name in catalog]
            missing = [name for name in requested if name not in catalog]
            unlocked.update(matched)
            parts = []
            if matched:
                parts.append("已解锁：" + ", ".join(matched))
            if missing:
                parts.append("未找到：" + ", ".join(missing))
            if not parts:
                parts.append("select: 后面没有有效工具名")
            return "；".join(parts) + "。解锁的工具现在可以直接调用。"

        keywords = [k for k in re.split(r"[\s,，]+", query.lower()) if k]
        hits = sorted(
            name for name, desc in catalog.items()
            if any(keyword in (name + " " + desc).lower() for keyword in keywords)
        )[:12]
        unlocked.update(hits)
        if not hits:
            return (
                f"没有匹配“{query}”的工具。可用工具："
                + ", ".join(sorted(catalog))
            )
        return "已解锁：" + ", ".join(hits) + "。现在可以直接调用它们。"

    def _check_tool_loop(self, session_key: str, tool_name: str, arguments: Any) -> tuple[bool, str]:
        """tool_loop_guard: 检测连续重复调用相同工具+参数

        Returns:
            (是否检测到循环, 错误信息)
        """
        history = self._tool_call_history.setdefault(session_key, [])

        # 记录本次调用（排序后的 JSON 作为指纹，避免键序不同绕过判重）
        call_sig = {
            "tool": tool_name,
            "args": json.dumps(arguments, ensure_ascii=False, sort_keys=True),
        }
        history.append(call_sig)

        # 只保留最近 10 次调用
        if len(history) > 10:
            history.pop(0)

        # 检查最近 N 次是否都是相同的工具+参数
        if len(history) >= self._tool_loop_threshold:
            recent = history[-self._tool_loop_threshold:]
            first = recent[0]
            if all(r["tool"] == first["tool"] and r["args"] == first["args"] for r in recent):
                return True, f"连续 {self._tool_loop_threshold} 次调用相同工具 `{tool_name}` 且参数相同"

        # 检查是否连续调用同一个工具（即使参数不同）
        if len(history) >= self._tool_loop_threshold + 2:
            recent = history[-(self._tool_loop_threshold + 2):]
            tool_names = [r["tool"] for r in recent]
            if len(set(tool_names)) == 1:
                return True, f"连续 {len(recent)} 次调用工具 `{tool_name}`，疑似陷入循环"

        return False, ""

    async def _check_tool_safety(self, tool_name: str, arguments: Any) -> tuple[bool, str]:
        """shell_safety: 检查工具调用是否安全

        Returns:
            (是否允许执行, 拒绝原因)
        """
        blocked_risks = getattr(self.config.agent, "blocked_tool_risks", None) or []
        if blocked_risks:
            get_tool = getattr(self.plugin_manager, "get_tool", None)
            tool_info = get_tool(tool_name) if get_tool else None
            if tool_info is not None and tool_info.risk in blocked_risks:
                return False, (
                    f"工具 '{tool_name}' 的风险等级为 {tool_info.risk}，"
                    "已被配置禁用（agent.blocked_tool_risks）。"
                )

        if tool_name != "shell":
            return True, ""

        command = str(arguments.get("command") or "").strip()
        if not command:
            return True, ""

        from plugins.shell_safety.plugin import ShellSafetyPlugin

        safety_plugin = ShellSafetyPlugin()
        allowed, reason = await safety_plugin.on_tool_pre(tool_name, arguments)
        return allowed, reason

    def _estimate_tokens(self, text: str) -> int:
        """估算文本的 Token 数（粗略估计：中文字符 ≈ 1 token，英文 ≈ 0.25 token）"""
        import re
        cn_chars = len(re.findall(r'[\u4e00-\u9fff]', text))
        other_chars = len(text) - cn_chars
        return int(cn_chars + other_chars * 0.25)

    def _build_system_with_memory(self) -> str:
        prompt = self._system_prompt
        if self.memory:
            try:
                memory_context = self.memory.get_context_block()
                if memory_context:
                    prompt += f"\n\n{memory_context}"
                    logger.debug("[agent] 记忆上下文已注入")
            except Exception as e:
                logger.warning(f"[agent] 记忆上下文获取失败: {e}")

        # context_pressure: 检查上下文 Token 压力
        token_count = self._estimate_tokens(prompt)
        if token_count > self._context_token_limit:
            logger.warning(
                "[context_pressure] 系统提示词 Token 超限: %d > %d，将截断记忆内容",
                token_count, self._context_token_limit,
            )
            # 截断：保留基础提示词，去掉记忆部分
            prompt = self._system_prompt
            logger.info("[context_pressure] 已截断记忆注入，当前 Token: %d", self._estimate_tokens(prompt))
        elif token_count > self._context_warning_threshold:
            logger.info(
                "[context_pressure] 系统提示词接近上限: %d / %d Token",
                token_count, self._context_token_limit,
            )

        if self.skills_loader:
            try:
                skills_summary = self.skills_loader.build_skills_summary()
                if skills_summary:
                    prompt += f"\n\n## 可用技能\n{skills_summary}"
                    logger.info(f"[agent] 技能摘要已注入，{len(self.skills_loader.list_skills())} 个技能")

                always_skills = self.skills_loader.get_always_skills()
                if always_skills:
                    always_content = self.skills_loader.load_skills_for_context(always_skills)
                    if always_content:
                        prompt += f"\n\n## 常驻技能\n{always_content}"
                        logger.info(f"[agent] 常驻技能已注入: {always_skills}")
            except Exception as e:
                logger.warning(f"[agent] 技能加载失败: {e}")

        if self.meme_service:
            try:
                meme_block = self.meme_service.build_prompt_block()
                if meme_block:
                    prompt += f"\n\n{meme_block}"
                    logger.info(f"[agent] meme 协议已注入，长度 {len(meme_block)} 字符")
                else:
                    logger.warning("[agent] meme_block 为空，可能没有可用图片分类")
            except Exception as e:
                logger.warning(f"[agent] meme 协议注入失败: {e}")
        else:
            logger.warning("[agent] meme_service 未初始化")

        # 好感度状态：关系阶段与心情用于调节语气（双时间尺度模型的短期维度）
        try:
            from ..affection import get_default

            affection_block = get_default().build_prompt_block()
            if affection_block:
                prompt += f"\n\n{affection_block}"
        except Exception as e:
            logger.debug("[agent] 好感度状态注入失败: %s", e)
        return prompt

    async def handle_message(
        self,
        session_key: str,
        text: str,
        channel: str = "cli",
        message_time: datetime | None = None,
        on_delta: StreamDeltaFn | None = None,
        media_paths: list[str] | None = None,
        chat_id: str = "",
    ) -> dict[str, Any]:
        """Serialize each session and roll back partial history on cancellation."""
        lock = self._session_locks.setdefault(session_key, asyncio.Lock())
        async with lock:
            session = self.session_manager.get_or_create(session_key)
            messages_before_turn = list(session.messages)
            tool_history_before_turn = list(self._tool_call_history.get(session_key, []))
            try:
                result = await self._handle_message_impl(
                    session_key=session_key,
                    text=text,
                    channel=channel,
                    message_time=message_time,
                    on_delta=on_delta,
                    media_paths=media_paths,
                    chat_id=chat_id,
                )
            except asyncio.CancelledError:
                session.messages = messages_before_turn
                if tool_history_before_turn:
                    self._tool_call_history[session_key] = tool_history_before_turn
                else:
                    self._tool_call_history.pop(session_key, None)
                logger.info("[agent] 回合已取消，会话已回滚: %s", session_key)
                raise
            except Exception:
                # 失败回合按“未发生”处理：回滚会话与守卫历史，
                # 避免留下只有 user、没有 assistant 的半截历史。
                session.messages = messages_before_turn
                if tool_history_before_turn:
                    self._tool_call_history[session_key] = tool_history_before_turn
                else:
                    self._tool_call_history.pop(session_key, None)
                logger.exception("[agent] 回合失败，会话已回滚: %s", session_key)
                raise
            else:
                # 守卫历史按“回合”生效，成功后清空，避免跨回合误判循环。
                self._tool_call_history.pop(session_key, None)
                return result

    async def _handle_message_impl(
        self,
        session_key: str,
        text: str,
        channel: str = "cli",
        message_time: datetime | None = None,
        on_delta: StreamDeltaFn | None = None,
        media_paths: list[str] | None = None,
        chat_id: str = "",
    ) -> dict[str, Any]:
        """处理用户消息，返回最终回复

        Args:
            session_key: 会话 key
            text: 用户消息
            channel: 渠道名
            message_time: 消息时间
            on_delta: 流式 delta 回调 (channel, chat_id, delta_type, data)
            media_paths: 附件图片本地路径列表（多模态分析）

        Returns:
            {"text": str, "media_paths": list[Path], "thinking": str, "tool_calls": list[dict]}
        """
        session = self.session_manager.get_or_create(session_key)

        if message_time is None:
            message_time = datetime.now(_tz_utc.utc)

        # 优先用调用方传入的真实目标；否则从 session_key 还原（scheduler 会话没有真实目标）
        chat_id = (
            chat_id
            or resolve_session_chat_id(session_key, channel)
            or (session_key.split(":")[-1] if ":" in session_key else session_key)
        )

        before_turn_ctx = BeforeTurnCtx(
            session_key=session_key,
            channel=channel,
            chat_id=chat_id,
            content=text,
            timestamp=message_time,
        )
        before_turn_ctx = await self.event_bus.emit(before_turn_ctx)
        if before_turn_ctx.abort:
            logger.info("[agent] before_turn 中断，回复: %s", before_turn_ctx.abort_reply)
            return {
                "text": before_turn_ctx.abort_reply,
                "media_paths": [],
                "thinking": "",
                "tool_calls": [],
            }

        await self.event_bus.emit(TurnStartEvent(session_key))

        # Fast path for greetings/acknowledgements. This avoids a model call,
        # tool routing, embedding lookup, and post-turn memory extraction for
        # messages whose intent is deterministic.
        if _is_simple_message(text):
            reply = _simple_reply(text)
            session.add_user_message(text)
            session.add_assistant_message(reply)
            self.event_bus.enqueue(
                AfterTurnCtx(
                    session_key=session_key,
                    channel=channel,
                    chat_id=chat_id,
                    reply=reply,
                    tools_used=tuple(),
                    thinking="",
                    will_dispatch=True,
                )
            )
            await self.event_bus.emit(TurnEndEvent(session_key, reply))
            self.event_bus.enqueue(
                TurnCommitted(
                    session_key=session_key,
                    input_message=text,
                    assistant_response=reply,
                    tools_used=[],
                    thinking="",
                )
            )
            return {"text": reply, "media_paths": [], "thinking": "", "tool_calls": []}

        if not session.messages or session.messages[0].role != "system":
            system_prompt = self._build_system_with_memory()
            if self.skills_loader:
                try:
                    routed = self.skills_loader.load_routed_skills(text)
                    if routed:
                        system_prompt += (
                            "\n\n## 本回合技能路由\n"
                            "以下技能根据用户请求匹配。遵循父技能流程，仅在需要时使用子技能细节，"
                            "并按检查→实现→验证→风险执行。\n\n" + routed
                        )
                except Exception as e:
                    logger.warning("[agent] 本回合技能路由失败: %s", e)
            system_prompt += build_current_session_prompt(channel=channel, chat_id=chat_id)
            session.messages.insert(0, _system_message(system_prompt))

        # turn_id 必须在记忆检索之前设置，被动 RAG 事件才能关联到本轮
        turn_id = uuid.uuid4().hex[:16]
        turn_token = current_turn_id.set(turn_id)

        retrieved_memory_block = ""
        if self.memory and _should_search_memory(text):
            try:
                memory_result = await self.memory.query(
                    MemoryQuery(
                        text=text,
                        intent="answer",
                        scope=MemoryScope(
                            session_key=session_key,
                            channel=channel,
                            chat_id=chat_id,
                        ),
                        limit=3,
                    )
                )
                retrieved_memory_block = memory_result.text_block
                if memory_result.records:
                    logger.info("[agent] 找到 %d 条相关记忆", len(memory_result.records))
            except Exception as e:
                self.event_bus.enqueue(
                    RetrievalCompleted(
                        session_key=session_key,
                        query=text,
                        hits=[],
                        error=str(e),
                        turn_id=current_turn_id.get(),
                    )
                )
        elif self.memory:
            logger.debug("[agent] 跳过记忆检索：消息未表现出记忆相关意图")

        time_envelope = build_message_time_envelope(
            message_time,
            timezone_name=self.config.scheduler.timezone,
        )
        user_text_with_time = time_envelope + text

        image_contents: list[dict[str, Any]] = []
        if media_paths:
            for p in media_paths:
                img = _encode_image_base64(p)
                if img:
                    image_contents.append(img)
                    logger.debug(f"[agent] 图片编码成功: {p}")
                else:
                    logger.warning(f"[agent] 图片编码失败: {p}")
            if image_contents:
                logger.info("[agent] 收到 %d 张图片，启用视觉分析", len(image_contents))

        if image_contents:
            session.add_user_message(user_text_with_time, images=image_contents)
        else:
            session.add_user_message(user_text_with_time)

        tool_call_records: list[dict[str, Any]] = []
        react_iteration_count = 0
        react_input_sum = 0
        react_input_peak = 0
        react_final_input = 0
        react_cache_prompt = 0
        react_cache_hit = 0
        last_history_messages = 0
        last_history_chars = 0

        final_response = ""
        final_thinking = ""
        all_tool_calls: list[dict[str, Any]] = []
        all_tools = _tools_for_message(self.plugin_manager.get_all_tools(), text, channel)
        tools_used_so_far: list[str] = []
        partial_reply = ""

        for iteration in range(self.config.agent.max_iterations):
            logger.info("[agent] 第 %d 轮推理", iteration + 1)

            messages = session.get_messages()

            before_reasoning_ctx = BeforeReasoningCtx(
                session_key=session_key,
                channel=channel,
                chat_id=chat_id,
                content=text,
                timestamp=message_time,
                skill_names=before_turn_ctx.skill_names,
                retrieved_memory_block=retrieved_memory_block,
                extra_hints=before_turn_ctx.extra_hints,
            )
            before_reasoning_ctx = await self.event_bus.emit(before_reasoning_ctx)
            if before_reasoning_ctx.abort:
                logger.info("[agent] before_reasoning 中断，回复: %s", before_reasoning_ctx.abort_reply)
                final_response = before_reasoning_ctx.abort_reply
                break

            prompt_render_ctx = PromptRenderCtx(
                session_key=session_key,
                channel=channel,
                chat_id=chat_id,
                content=text,
                timestamp=message_time,
                history=messages,
                skill_names=before_reasoning_ctx.skill_names,
                retrieved_memory_block=before_reasoning_ctx.retrieved_memory_block,
                extra_hints=before_reasoning_ctx.extra_hints,
            )
            prompt_render_ctx = await self.event_bus.emit(prompt_render_ctx)

            rendered_messages = list(prompt_render_ctx.history)
            context_parts = []
            if prompt_render_ctx.retrieved_memory_block:
                context_parts.append("## 与本轮相关的记忆\n" + prompt_render_ctx.retrieved_memory_block)
            if prompt_render_ctx.extra_hints:
                context_parts.append("## 本轮附加提示\n" + "\n".join(prompt_render_ctx.extra_hints))
            if context_parts:
                insert_at = 1 if rendered_messages and rendered_messages[0].get("role") == "system" else 0
                rendered_messages.insert(insert_at, {
                    "role": "system",
                    "content": "\n\n".join(context_parts),
                })

            before_step_ctx = BeforeStepCtx(
                session_key=session_key,
                channel=channel,
                chat_id=chat_id,
                iteration=iteration,
            )
            before_step_ctx = await self.event_bus.emit(before_step_ctx)
            if before_step_ctx.early_stop:
                logger.info("[agent] before_step 提前终止，回复: %s", before_step_ctx.early_stop_reply)
                final_response = before_step_ctx.early_stop_reply
                break

            # 懒加载模式下每轮重新计算可见工具，本轮新解锁的工具下一轮即可见
            step_tools = self._select_tools(session_key, all_tools)
            if before_step_ctx.visible_tool_names is not None:
                visible = before_step_ctx.visible_tool_names
                step_tools = [
                    tool for tool in step_tools
                    if tool.get("function", {}).get("name") in visible
                ]
            step_tool_names = {tool.get("function", {}).get("name") for tool in step_tools}

            async def _delta(delta: dict[str, str]) -> None:
                if on_delta:
                    await on_delta(channel, session_key, "streaming_delta", delta)

            use_vl = False
            if self._vl_llm is not None:
                for msg in messages:
                    content = msg.get("content")
                    if isinstance(content, list):
                        for part in content:
                            if isinstance(part, dict) and part.get("type") == "image_url":
                                use_vl = True
                                break
                        if use_vl:
                            break

            active_llm = self._vl_llm if use_vl else self.llm
            if use_vl and iteration == 0:
                logger.info("[agent] 使用视觉模型进行推理")

            response = await active_llm.chat(
                messages=rendered_messages,
                tools=step_tools if step_tools else None,
                max_tokens=self.config.agent.max_tokens,
                on_delta=_delta if on_delta and iteration == 0 else None,
            )

            react_iteration_count += 1
            react_input_sum += response.prompt_tokens
            react_input_peak = max(react_input_peak, response.prompt_tokens)
            react_final_input = response.prompt_tokens
            react_cache_prompt += response.cache_prompt_tokens
            react_cache_hit += response.cache_hit_tokens
            last_history_messages = len(messages)
            last_history_chars = sum(
                len(msg.get("content")) if isinstance(msg.get("content"), str) else 0
                for msg in messages
            )

            if response.thinking:
                final_thinking += response.thinking + "\n\n"

            if response.tool_calls:
                tool_call_dicts = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": _format_arguments(tc.arguments),
                        },
                    }
                    for tc in response.tool_calls
                ]
                session.add_assistant_message(response.content or "", tool_calls=tool_call_dicts)

                tool_names = [tc.name for tc in response.tool_calls]
                tools_used_so_far.extend(tool_names)

                stop_after_step = False
                for tool_index, tc in enumerate(response.tool_calls):
                    # 参数解析失败时不要拿空参数去执行工具，
                    # 否则可能用默认值触发错误动作。回填明确错误让模型重试。
                    if getattr(tc, "arguments_error", None):
                        result = (
                            "[tool_arguments_invalid] 参数解析失败，本调用未执行："
                            f"{tc.arguments_error}。请修正参数后重试。"
                        )
                        session.add_tool_result(tc.id, tc.name, result)
                        tool_call_records.append({
                            "name": tc.name,
                            "args": _format_arguments(tc.arguments),
                            "result": result,
                            "result_preview": result[:200],
                            "status": "error",
                        })
                        all_tool_calls.append({
                            "name": tc.name,
                            "args": "（参数解析失败）",
                            "status": "error",
                            "result_preview": result[:200],
                        })
                        continue

                    # tool_loop_guard: 检测工具循环
                    loop_detected, loop_msg = self._check_tool_loop(session_key, tc.name, tc.arguments)
                    if loop_detected:
                        logger.warning("[tool_loop_guard] %s", loop_msg)
                        result = f"[tool_loop_guard] {loop_msg} 请尝试其他方法或向用户说明情况。"
                        session.add_tool_result(tc.id, tc.name, result)
                        tool_call_records.append({
                            "name": tc.name, "args": _format_arguments(tc.arguments),
                            "result": result, "result_preview": result[:200], "status": "blocked",
                        })
                        final_response = "喵... 我好像陷入了循环，换个方式试试？"
                        stop_after_step = True
                        for skipped in response.tool_calls[tool_index + 1:]:
                            session.add_tool_result(
                                skipped.id,
                                skipped.name,
                                "[cancelled] 前序工具调用被安全策略终止，本调用未执行。",
                            )
                        break

                    # shell_safety: 检查危险命令
                    safety_allowed, safety_reason = await self._check_tool_safety(tc.name, tc.arguments)
                    if not safety_allowed:
                        logger.warning("[shell_safety] %s", safety_reason)
                        result = f"[shell_safety] {safety_reason}"
                        session.add_tool_result(tc.id, tc.name, result)
                        tool_call_records.append({
                            "name": tc.name, "args": _format_arguments(tc.arguments),
                            "result": result, "result_preview": result[:200], "status": "blocked",
                        })
                        final_response = "喵... 这个命令不安全，我不能执行哦~"
                        stop_after_step = True
                        for skipped in response.tool_calls[tool_index + 1:]:
                            session.add_tool_result(
                                skipped.id,
                                skipped.name,
                                "[cancelled] 前序工具调用被安全策略终止，本调用未执行。",
                            )
                        break

                    tool_info = {"name": tc.name, "args": _format_arguments(tc.arguments), "status": "running"}
                    all_tool_calls.append(tool_info)

                    if on_delta:
                        await on_delta(channel, session_key, "tool_call_start", tool_info)

                    if self._lazy_tools_enabled() and tc.name == _TOOL_SEARCH_NAME:
                        result = self._run_tool_search(session_key, tc.arguments)
                    elif self._lazy_tools_enabled() and tc.name not in step_tool_names:
                        # 未解锁的工具不执行，先引导模型去 tool_search
                        result = (
                            f"[tool_not_loaded] 工具 '{tc.name}' 尚未加载。"
                            f'请先调用 tool_search(query="select:{tc.name}") 解锁后再调用。'
                        )
                    else:
                        logger.info("[agent] 调用工具: %s(%s)", tc.name, tc.arguments)
                        result = await self.plugin_manager.execute_tool(
                            tc.name, tc.arguments, session_key=session_key, channel=channel
                        )
                    logger.info("[agent] 工具结果: %s", result[:200] if result else "(空)")

                    tool_info["status"] = "done"
                    tool_info["result_preview"] = result[:200] if result else ""
                    tool_info["result"] = result or ""
                    tool_call_records.append(dict(tool_info))

                    if on_delta:
                        await on_delta(channel, session_key, "tool_call_done", tool_info)

                    session.add_tool_result(tc.id, tc.name, result)

                after_step_ctx = AfterStepCtx(
                    session_key=session_key,
                    channel=channel,
                    chat_id=chat_id,
                    iteration=iteration,
                    tools_called=tuple(tool_names),
                    partial_reply=partial_reply,
                    tools_used_so_far=tuple(tools_used_so_far),
                    has_more=not stop_after_step,
                )
                await self.event_bus.fanout(after_step_ctx)
                if stop_after_step:
                    session.add_assistant_message(final_response)
                    break
                continue

            if response.content:
                final_response = response.content
                partial_reply = response.content
                session.add_assistant_message(response.content)

                after_step_ctx = AfterStepCtx(
                    session_key=session_key,
                    channel=channel,
                    chat_id=chat_id,
                    iteration=iteration,
                    tools_called=tuple(),
                    partial_reply=partial_reply,
                    tools_used_so_far=tuple(tools_used_so_far),
                    has_more=False,
                )
                await self.event_bus.fanout(after_step_ctx)
                break

        if not final_response:
            final_response = "喵... 番茄猫卡住了，请再说一次？(・_・;)"
            # 迭代耗尽时历史通常停在 tool 消息上，必须补一条 assistant
            # 收尾，否则会话无法正常闭环（部分模型/网关会拒绝或行为异常）。
            session.add_assistant_message(final_response)

        after_reasoning_ctx = AfterReasoningCtx(
            session_key=session_key,
            channel=channel,
            chat_id=chat_id,
            tools_used=tuple(tools_used_so_far),
            thinking=final_thinking.strip(),
            reply=final_response,
        )
        after_reasoning_ctx = await self.event_bus.emit(after_reasoning_ctx)
        final_response = after_reasoning_ctx.reply
        final_thinking = after_reasoning_ctx.thinking or final_thinking

        media_paths_list: list[Path] = []
        if self.meme_service and final_response:
            try:
                meme_result = self.meme_service.decorate_reply(final_response)
                final_response = meme_result.text
                media_paths_list = meme_result.media_paths
                if media_paths_list:
                    logger.info(f"[meme] 匹配到 {len(media_paths_list)} 个媒体")
            except Exception as e:
                logger.warning(f"[meme] 处理失败: {e}")

        if self.memory and final_response:
            try:
                self.memory.add_journal_entry(
                    f"用户: {self._journal_text(text)}\n番茄猫: {self._journal_text(final_response)}"
                )
            except Exception:
                pass

            asyncio.create_task(self._post_conversation_memory(
                text,
                final_response,
                session_key=session_key,
                channel=channel,
                chat_id=chat_id,
                has_media=bool(media_paths),
            ))

        after_turn_ctx = AfterTurnCtx(
            session_key=session_key,
            channel=channel,
            chat_id=chat_id,
            reply=final_response,
            tools_used=tuple(tools_used_so_far),
            thinking=final_thinking.strip(),
            will_dispatch=True,
        )
        self.event_bus.enqueue(after_turn_ctx)

        await self.event_bus.emit(TurnEndEvent(session_key, final_response))

        self.event_bus.enqueue(
            TurnCommitted(
                session_key=session_key,
                input_message=text,
                assistant_response=final_response,
                tools_used=tools_used_so_far,
                thinking=final_thinking.strip(),
                turn_id=turn_id,
                tool_calls=tool_call_records,
                react_iteration_count=react_iteration_count or None,
                react_input_sum_tokens=react_input_sum or None,
                react_input_peak_tokens=react_input_peak or None,
                react_final_input_tokens=react_final_input or None,
                react_cache_prompt_tokens=react_cache_prompt or None,
                react_cache_hit_tokens=react_cache_hit or None,
                history_messages=last_history_messages or None,
                history_chars=last_history_chars or None,
                prompt_tokens=react_final_input or None,
            )
        )
        current_turn_id.reset(turn_token)

        return {
            "text": final_response,
            "media_paths": media_paths_list,
            "thinking": final_thinking.strip(),
            "tool_calls": all_tool_calls,
        }

    @staticmethod
    def _journal_text(value: str) -> str:
        """把单轮内容压成一行摘要：折叠换行与多余空白，超长时截断并加省略号。"""
        text = re.sub(r"\s+", " ", (value or "")).strip()
        if len(text) <= _JOURNAL_MAX_CHARS:
            return text
        return text[:_JOURNAL_MAX_CHARS].rstrip() + "…"

    async def _post_conversation_memory(
        self,
        user_text: str,
        assistant_text: str,
        *,
        session_key: str = "",
        channel: str = "",
        chat_id: str = "",
        has_media: bool = False,
    ) -> None:
        if not self.memory:
            return

        # 带图片的回合往往是"看图说话"，内容是对画面的描述而非用户事实，
        # 提取进长期记忆只会污染检索，直接跳过。
        if has_media:
            logger.debug("[memory] 含图片的回合跳过记忆提取 session=%s", session_key)
            return

        # 定时任务触发的是系统内部回合（内容多为提醒语），不是用户表达，写进长期记忆会污染检索
        if session_key.startswith("scheduler:"):
            logger.debug("[memory] 定时任务回合跳过记忆提取 session=%s", session_key)
            return

        try:
            await self.memory.extract_and_pending(
                user_text=user_text,
                assistant_text=assistant_text,
                llm_call=self._fast_llm.simple_chat,
                scope=MemoryScope(
                    session_key=session_key,
                    channel=channel,
                    chat_id=chat_id,
                ),
            )

            if self.memory.tick_conversation():
                logger.info("[agent] 对话轮次达到阈值，触发记忆整合")
                await self.memory.consolidate()
        except Exception as e:
            logger.warning(f"[agent] 对话后记忆处理失败: {e}")


def _system_message(content: str) -> Any:
    from ..session import ChatMessage
    return ChatMessage(role="system", content=content)


def _format_arguments(args: dict[str, Any]) -> str:
    import json
    return json.dumps(args, ensure_ascii=False)
