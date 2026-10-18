"""番茄猫 Agent 核心循环（流式）"""

from __future__ import annotations

import asyncio
import base64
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

        # context_pressure: 上下文压力管理
        self._context_token_limit = 12000  # Token 上限阈值
        self._context_warning_threshold = 8000  # 警告阈值

    def _check_tool_loop(self, session_key: str, tool_name: str, arguments: Any) -> tuple[bool, str]:
        """tool_loop_guard: 检测连续重复调用相同工具+参数

        Returns:
            (是否检测到循环, 错误信息)
        """
        history = self._tool_call_history.setdefault(session_key, [])

        # 记录本次调用
        call_sig = {"tool": tool_name, "args": str(arguments)}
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
        return prompt

    async def handle_message(
        self,
        session_key: str,
        text: str,
        channel: str = "cli",
        message_time: datetime | None = None,
        on_delta: StreamDeltaFn | None = None,
        media_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """Serialize each session and roll back partial history on cancellation."""
        lock = self._session_locks.setdefault(session_key, asyncio.Lock())
        async with lock:
            session = self.session_manager.get_or_create(session_key)
            messages_before_turn = list(session.messages)
            tool_history_before_turn = list(self._tool_call_history.get(session_key, []))
            try:
                return await self._handle_message_impl(
                    session_key=session_key,
                    text=text,
                    channel=channel,
                    message_time=message_time,
                    on_delta=on_delta,
                    media_paths=media_paths,
                )
            except asyncio.CancelledError:
                session.messages = messages_before_turn
                if tool_history_before_turn:
                    self._tool_call_history[session_key] = tool_history_before_turn
                else:
                    self._tool_call_history.pop(session_key, None)
                logger.info("[agent] 回合已取消，会话已回滚: %s", session_key)
                raise

    async def _handle_message_impl(
        self,
        session_key: str,
        text: str,
        channel: str = "cli",
        message_time: datetime | None = None,
        on_delta: StreamDeltaFn | None = None,
        media_paths: list[str] | None = None,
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

        chat_id = session_key.split(":")[-1] if ":" in session_key else session_key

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
            system_prompt += build_current_session_prompt(channel=channel, chat_id=session_key)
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
        tools = _tools_for_message(self.plugin_manager.get_all_tools(), text, channel)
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

            step_tools = tools
            if before_step_ctx.visible_tool_names is not None:
                visible = before_step_ctx.visible_tool_names
                step_tools = [
                    tool for tool in tools
                    if tool.get("function", {}).get("name") in visible
                ]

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
                self.memory.add_journal_entry(f"用户: {text[:100]}\n番茄猫: {final_response[:100]}")
            except Exception:
                pass

            asyncio.create_task(self._post_conversation_memory(
                text,
                final_response,
                session_key=session_key,
                channel=channel,
                chat_id=chat_id,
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

    async def _post_conversation_memory(
        self,
        user_text: str,
        assistant_text: str,
        *,
        session_key: str = "",
        channel: str = "",
        chat_id: str = "",
    ) -> None:
        if not self.memory:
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
