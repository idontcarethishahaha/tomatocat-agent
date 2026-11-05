from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..mcp_client import MCPClient
from ..memory import MemoryEngine
from .reminders import LocalReminders, Reminder

log = logging.getLogger(__name__)

_STATE_ID_LIMIT = 5_000
# 事件去重（ack 与 seen_ids）保留时长：过期后允许重推，避免一条内容被永久静默
_ACK_TTL_HOURS = 24
_SEEN_TTL_HOURS = 24
# 推送节流：参考 akashic-agent 的 anyaction 配额，避免提高抓取频率后刷屏
_MAX_PUSHES_PER_DAY = 12
_MIN_PUSH_INTERVAL_SECONDS = 900
# 主动找话题（对应 akashic 的 anyaction）：用户静默越久，越容易主动开口
_TOPIC_DAILY_MAX = 4
_TOPIC_MIN_INTERVAL_SECONDS = 7200
_TOPIC_IDLE_MINUTES = 45
_TOPIC_PROB_MIN = 0.05
_TOPIC_PROB_MAX = 0.35


@dataclass
class ProactiveEvent:
    event_id: str
    source_type: str
    source_name: str
    title: str
    content: str = ""
    url: str = ""
    timestamp: float = 0.0
    ack_tool: str = ""
    server: str = ""


@dataclass
class ProactiveItem:
    event: ProactiveEvent
    score: float = 0.0
    reason: str = ""
    status: str = "new"  # new / interesting / discarded / delivered


class ProactiveEngine:
    def __init__(
        self,
        workspace: Path,
        mcp: MCPClient,
        memory: MemoryEngine,
        llm_call_fn: Any,
        send_fn: Any,
        poll_interval: int = 300,
        target_channel: str = "telegram",
        target_chat_id: str = "",
        targets: list[tuple[str, str]] | None = None,
        sources_config_file: str = "proactive_sources.json",
    ):
        self.workspace = workspace
        self.mcp = mcp
        self.memory = memory
        self._llm_call = llm_call_fn
        self._send = send_fn
        self.poll_interval = poll_interval
        self.target_channel = target_channel
        self.target_chat_id = target_chat_id
        # 多目标：[(channel, chat_id), ...]；未配置时回退到旧的两个参数
        self.targets = list(targets) if targets else [(target_channel, target_chat_id)]
        self.sources_config_file = sources_config_file
        self._items: dict[str, ProactiveItem] = {}
        self._seen_ids: set[str] = set()
        self._delivered_ids: set[str] = set()
        self._seen_at: dict[str, float] = {}
        self._delivered_at: dict[str, float] = {}
        self._pending_acks: dict[str, dict[str, str]] = {}
        # 最近推送时间戳，用于每日配额与推送冷却
        self._push_log: list[float] = []
        # 已判定为值得推送、但因冷却/配额暂未发出的内容，冷却结束后直接推送
        self._pending_items: list[ProactiveItem] = []
        # 主动找话题的发送时间戳，用于每日上限与最小间隔
        self._topic_log: list[float] = []
        # 每个 MCP server 上次拉取时间，用于按 server 独立限频
        self._last_poll: dict[str, float] = {}
        # 每轮各数据源返回条数 / 其中新事件条数，用于解释“为什么是 0 条”
        self._fetch_stats: dict[str, tuple[int, int]] = {}
        self._running = False
        self._task: asyncio.Task | None = None
        self._state_path = workspace / "proactive_state.json"
        self._load_state()

    def _load_state(self) -> None:
        state_paths = (self._state_path, self._state_path.with_suffix(self._state_path.suffix + ".bak"))
        for state_path in state_paths:
            if not state_path.exists():
                continue
            try:
                data = json.loads(state_path.read_text(encoding="utf-8"))
                self._seen_ids = set(data.get("seen_ids", []))
                self._delivered_ids = set(data.get("delivered_ids", []))
                self._seen_at = self._load_timestamps(data.get("seen_at"), self._seen_ids)
                self._delivered_at = self._load_timestamps(data.get("delivered_at"), self._delivered_ids)
                raw_pending = data.get("pending_acks", {})
                self._pending_acks = self._normalize_pending_acks(raw_pending)
                raw_push = data.get("push_log", [])
                self._push_log = [float(t) for t in raw_push] if isinstance(raw_push, list) else []
                raw_topic = data.get("topic_log", [])
                self._topic_log = [float(t) for t in raw_topic] if isinstance(raw_topic, list) else []
                log.info(f"[proactive] 已加载状态，已处理 {len(self._seen_ids)} 条")
                return
            except Exception as e:
                log.warning("[proactive] 状态加载失败 %s: %s", state_path, e)

    @staticmethod
    def _event_key(server: str, event_id: str) -> str:
        return f"{server}:{event_id}"

    @staticmethod
    def _load_timestamps(raw: Any, ids: set[str]) -> dict[str, float]:
        now = time.time()
        timestamps = dict(raw) if isinstance(raw, dict) else {}
        return {event_id: float(timestamps.get(event_id, now)) for event_id in ids}

    def _normalize_pending_acks(self, raw: Any) -> dict[str, dict[str, str]]:
        if not isinstance(raw, dict):
            return {}
        normalized = {}
        for stored_key, metadata in raw.items():
            if not isinstance(metadata, dict):
                continue
            server = str(metadata.get("server", ""))
            event_id = str(metadata.get("event_id", stored_key))
            normalized[self._event_key(server, event_id)] = {
                "server": server,
                "ack_tool": str(metadata.get("ack_tool", "")),
                "event_id": event_id,
            }
        return normalized

    def _remember_seen(self, event: ProactiveEvent) -> None:
        key = self._event_key(event.server, event.event_id)
        self._seen_ids.add(key)
        self._seen_at[key] = time.time()

    def _remember_delivered(self, event: ProactiveEvent) -> None:
        key = self._event_key(event.server, event.event_id)
        self._delivered_ids.add(key)
        self._delivered_at[key] = time.time()

    def _is_known(self, event: ProactiveEvent) -> bool:
        key = self._event_key(event.server, event.event_id)
        # Raw IDs are retained for compatibility with pre-composite state files.
        return key in self._seen_ids or key in self._delivered_ids or event.event_id in self._seen_ids or event.event_id in self._delivered_ids

    @staticmethod
    def _prune_ids(
        ids: set[str], timestamps: dict[str, float], ttl_hours: float = _SEEN_TTL_HOURS
    ) -> None:
        now = time.time()
        for event_id in ids:
            timestamps.setdefault(event_id, now)
        if ttl_hours > 0:
            expired = {
                event_id for event_id in ids
                if now - timestamps.get(event_id, now) > ttl_hours * 3600
            }
            ids.difference_update(expired)
            for event_id in expired:
                timestamps.pop(event_id, None)
        keep = set(sorted(ids, key=lambda item: timestamps[item], reverse=True)[:_STATE_ID_LIMIT])
        ids.intersection_update(keep)
        for event_id in list(timestamps):
            if event_id not in keep:
                timestamps.pop(event_id, None)

    def _save_state(self) -> None:
        self._prune_ids(self._seen_ids, self._seen_at)
        self._prune_ids(self._delivered_ids, self._delivered_at)
        # 推送记录只保留最近 24h，跨天后自动重新计数
        cutoff = time.time() - 24 * 3600
        self._push_log = [t for t in self._push_log if t >= cutoff]
        self._topic_log = [t for t in self._topic_log if t >= cutoff]
        data = {
            "seen_ids": list(self._seen_ids),
            "delivered_ids": list(self._delivered_ids),
            "seen_at": self._seen_at,
            "delivered_at": self._delivered_at,
            "pending_acks": self._pending_acks,
            "push_log": self._push_log,
            "topic_log": self._topic_log,
        }
        tmp = self._state_path.with_suffix(self._state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        if self._state_path.exists():
            try:
                json.loads(self._state_path.read_text(encoding="utf-8"))
                shutil.copy2(self._state_path, self._state_path.with_suffix(self._state_path.suffix + ".bak"))
            except (OSError, json.JSONDecodeError):
                pass
        tmp.replace(self._state_path)

    def _load_sources(self) -> list[dict[str, Any]]:
        p = self.workspace / self.sources_config_file
        if not p.exists():
            return []
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return [s for s in data.get("sources", []) if s.get("enabled", False) and s.get("channel") == "content"]
        except Exception as e:
            log.warning(f"[proactive] 源配置加载失败: {e}")
            return []

    async def _fetch_events(self) -> list[ProactiveEvent]:
        sources = self._load_sources()
        events = []
        self._fetch_stats = {}

        for source in sources:
            server = source.get("server", "")
            get_tool = source.get("get_tool", "")
            if not server or not get_tool:
                continue

            # 源配置可用 poll_interval_seconds 为该 server 单独限频，默认沿用全局间隔
            interval = int(source.get("poll_interval_seconds", self.poll_interval) or 0)
            now = time.time()
            last_poll = self._last_poll.get(server, 0.0)
            if interval > 0 and last_poll and now - last_poll < interval:
                continue
            self._last_poll[server] = now

            tool_name = f"mcp_{server}__{get_tool}"
            try:
                # MCP 配置缺失或对应服务启动失败时，call_tool 只会返回
                # 一段错误字符串；提前检查可避免把该字符串当 JSON 解析。
                available = {t.name for t in self.mcp.get_tools()}
                if tool_name not in available:
                    log.warning(
                        "[proactive] MCP 工具未注册: %s（当前可用: %s）",
                        tool_name,
                        ", ".join(sorted(available)) or "无",
                    )
                    continue
                result = await self.mcp.call_tool(tool_name, {})
                if isinstance(result, str):
                    if not result.strip():
                        log.warning("[proactive] %s 返回空响应", tool_name)
                        continue
                    try:
                        events_data = json.loads(result)
                    except json.JSONDecodeError as exc:
                        # Do not let a malformed/HTML MCP response abort other sources.
                        log.warning("[proactive] %s 返回非 JSON 响应: %r (%s)", tool_name, result[:200], exc)
                        continue
                else:
                    events_data = result
                if not isinstance(events_data, list):
                    continue

                raw_count = 0
                new_count = 0
                for ev in events_data:
                    # 数据源主动上报的异常（抓取超时/解析失败等），避免静默空结果
                    if ev.get("kind") == "error":
                        log.warning(
                            "[proactive] %s 数据源异常: %s",
                            ev.get("source_name", server),
                            ev.get("content", ""),
                        )
                        continue
                    if ev.get("kind") != "content":
                        continue
                    event_id = ev.get("event_id", "")
                    if not event_id:
                        continue
                    raw_count += 1
                    event = ProactiveEvent(
                        event_id=event_id,
                        source_type=ev.get("source_type", server),
                        source_name=ev.get("source_name", server),
                        title=ev.get("title", ""),
                        content=ev.get("content", ""),
                        url=ev.get("url", ""),
                        timestamp=datetime.now().timestamp(),
                        ack_tool=source.get("ack_tool", ""),
                        server=server,
                    )
                    if not self._is_known(event):
                        events.append(event)
                        new_count += 1
                self._fetch_stats[server] = (raw_count, new_count)

            except Exception as e:
                log.warning(f"[proactive] 获取 {server}/{get_tool} 失败: {e}")

        if events:
            log.debug("[proactive] 获取到 %d 条新事件", len(events))
        else:
            log.debug("[proactive] 本轮无新事件")
        return events

    async def _ack_event(self, event: ProactiveEvent) -> bool:
        if not event.ack_tool or not event.server:
            return True
        try:
            result = await self.mcp.call_tool(
                f"mcp_{event.server}__{event.ack_tool}",
                {"event_ids": [event.event_id], "ttl_hours": _ACK_TTL_HOURS},
            )
            if isinstance(result, str) and result.lstrip().startswith(("错误", "调用失败")):
                raise RuntimeError(result)
            event_key = self._event_key(event.server, event.event_id)
            self._pending_acks.pop(event_key, None)
            self._pending_acks.pop(event.event_id, None)
            return True
        except Exception as exc:
            event_key = self._event_key(event.server, event.event_id)
            self._pending_acks[event_key] = {
                "server": event.server,
                "ack_tool": event.ack_tool,
                "event_id": event.event_id,
            }
            log.warning("[proactive] ack failed event_id=%s: %s", event.event_id, exc)
            return False

    async def _retry_pending_acks(self) -> None:
        for stored_key, metadata in list(self._pending_acks.items()):
            event_id = metadata.get("event_id", stored_key)
            await self._ack_event(ProactiveEvent(
                event_id=event_id,
                source_type="pending_ack",
                source_name=metadata.get("server", ""),
                title="",
                server=metadata.get("server", ""),
                ack_tool=metadata.get("ack_tool", ""),
            ))
        self._save_state()

    async def _judge_interesting(self, events: list[ProactiveEvent]) -> list[ProactiveItem]:
        if not events:
            return []

        import re

        memory_context = self.memory.get_context_block()[:500]
        # 批量判定：一轮只发少量模型请求（每条内容单独调一次会被接口限流打成 429）
        chunk_size = 4
        items: list[ProactiveItem] = []

        for start in range(0, len(events), chunk_size):
            chunk = events[start:start + chunk_size]
            listing = "\n\n".join(
                f"{idx}. 标题: {event.title}\n   来源: {event.source_name}\n   内容: {event.content[:200]}"
                for idx, event in enumerate(chunk, 1)
            )
            prompt = f"""请判断以下内容是否值得推送给用户。

用户是 AI Agent / LLM 工程方向的开发者，通常对 Agent 架构、工具调用、推理与评测、
上下文/记忆、训练与对齐等偏工程实践的内容感兴趣；纯理论或与 AI 工程无关的内容不值得推送。

【用户记忆摘要】
{memory_context}

【待判断内容】
{listing}

请对每一条给出判断，只输出 JSON 数组，不要其他文字：
[{{"index": 1, "score": 0-10, "interesting": "yes 或 no", "reason": "一句话理由"}}]"""

            try:
                result = await self._llm_call(prompt)
            except Exception as e:
                log.warning(f"[proactive] 批量判断失败（本轮跳过这些候选）: {e}")
                continue

            text = result if isinstance(result, str) else result.get("content", "")
            judged: dict[int, dict] = {}
            array_match = re.search(r"\[.*\]", text, re.DOTALL)
            if array_match:
                try:
                    for row in json.loads(array_match.group()):
                        if isinstance(row, dict):
                            judged[int(row.get("index", 0))] = row
                except Exception:
                    pass

            for idx, event in enumerate(chunk, 1):
                row = judged.get(idx)
                if row is None:
                    # 该条没拿到结论：不记 seen、不 ack，下一轮重新判定
                    continue
                try:
                    score = float(row.get("score", 5.0))
                except Exception:
                    score = 5.0
                interesting = str(row.get("interesting", "no")).lower() == "yes"
                item = ProactiveItem(
                    event=event,
                    score=score,
                    reason=str(row.get("reason", "")),
                    status="interesting" if interesting and score >= 5 else "discarded",
                )
                if item.status == "discarded":
                    self._remember_seen(event)
                    await self._ack_event(event)
                items.append(item)

        self._save_state()
        return items

    async def _generate_push_message(self, items: list[ProactiveItem]) -> str:
        if not items:
            return ""

        items_text = "\n\n".join(
            f"{i+1}. {item.event.title}\n   {item.event.content[:150]}\n   {item.event.url}"
            for i, item in enumerate(items[:5])
        )

        prompt = f"""请把以下有趣的内容整理成一条亲切的推送消息，用番茄猫的口吻。

要求：
- 用可爱的语气，带颜文字
- 每条内容用简短的话概括
- 最后引导用户回复讨论

【内容】
{items_text}"""

        try:
            result = await self._llm_call(prompt)
            return result if isinstance(result, str) else result.get("content", "")
        except Exception as e:
            log.warning(f"[proactive] 生成推送消息失败: {e}")
            return f"喵~ 为你找到 {len(items)} 条有意思的内容！(≧∇≦)ﾉ\n\n{items_text}"

    def _fetch_stats_text(self) -> str:
        """把各数据源“返回条数 / 新事件条数”拼成一段说明，便于解释 0 条的原因。"""
        if not self._fetch_stats:
            return ""
        parts = [
            f"{server} 返回 {raw} 条、新 {new} 条"
            for server, (raw, new) in self._fetch_stats.items()
        ]
        return "（" + "，".join(parts) + "）"

    def _delivery_gate(self) -> str:
        """推送准入：返回空串表示可推，否则返回被拦截原因。"""
        now = time.time()
        recent = [t for t in self._push_log if now - t < 24 * 3600]
        if len(recent) >= _MAX_PUSHES_PER_DAY:
            return f"最近 24h 推送已达上限 {_MAX_PUSHES_PER_DAY} 条"
        if recent and now - max(recent) < _MIN_PUSH_INTERVAL_SECONDS:
            remain = int(_MIN_PUSH_INTERVAL_SECONDS - (now - max(recent))) // 60
            return f"推送冷却中，约 {max(remain, 1)} 分钟后再试"
        return ""

    def _last_user_idle_minutes(self) -> float:
        """用日记里最近一条记录的时间估算用户静默时长（单位：分钟）。"""
        journal_dir = getattr(self.memory, "journal_dir", None)
        if not journal_dir:
            journal_dir = self.workspace / "memory" / "journal"
        latest = 0.0
        today = datetime.now().date()
        for offset in range(3):
            day = today - timedelta(days=offset)
            path = Path(journal_dir) / f"{day.isoformat()}.md"
            if not path.exists():
                continue
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    match = re.match(r"## (\d{2}):(\d{2})", line.strip())
                    if not match:
                        continue
                    at = datetime.combine(
                        day, datetime.strptime(f"{match.group(1)}:{match.group(2)}", "%H:%M").time()
                    ).timestamp()
                    latest = max(latest, at)
                latest = max(latest, path.stat().st_mtime)
            except (OSError, ValueError):
                continue
        if not latest:
            # 没有任何日记：视为长时间静默（用一个大数而不是 inf，避免 int() 溢出）
            return 1_000_000.0
        return max(0.0, (time.time() - latest) / 60.0)

    def _topic_gate(self) -> str:
        """主动找话题的准入判断：返回空串表示可以开口，否则返回跳过原因。"""
        now = time.time()
        recent = [t for t in self._topic_log if now - t < 24 * 3600]
        if len(recent) >= _TOPIC_DAILY_MAX:
            return f"主动话题已达每日上限 {_TOPIC_DAILY_MAX} 次"
        if recent and now - max(recent) < _TOPIC_MIN_INTERVAL_SECONDS:
            return "距上次主动话题不足 2 小时"
        if self._pending_items:
            return "有待推送内容，先不叠加闲聊"
        if self._push_log and now - max(self._push_log) < _MIN_PUSH_INTERVAL_SECONDS:
            return "刚推送过内容，先不打扰"

        idle = self._last_user_idle_minutes()
        if idle < _TOPIC_IDLE_MINUTES:
            return f"用户 {int(idle)} 分钟前刚聊过，不打扰"

        idle_factor = 1.0 - math.exp(-idle / _TOPIC_IDLE_MINUTES)
        p = _TOPIC_PROB_MIN + (_TOPIC_PROB_MAX - _TOPIC_PROB_MIN) * idle_factor
        if random.random() >= p:
            return f"概率门未通过（p={p:.2f}，静默 {min(int(idle), 1440)} 分钟）"
        return ""

    async def _maybe_start_topic(self) -> None:
        """没有新内容可推时，由番茄猫主动发起一个话题（对应 akashic 的 anyaction）。"""
        reason = self._topic_gate()
        if reason:
            log.debug("[proactive] 主动话题跳过：%s", reason)
            return

        idle = min(int(self._last_user_idle_minutes()), 1440)
        memory_context = self.memory.get_context_block()[:500]
        journal = ""
        try:
            journal = self.memory.get_recent_journal(days=2, max_chars=600)
        except Exception:
            journal = ""

        prompt = f"""你是番茄猫，一只住在用户电脑里的像素猫助手。用户已经 {idle} 分钟没跟你说话了。

请主动开口找一个话题，规则：
- 只写 1-2 句话，口语化、自然，像朋友随口聊天，带一个猫系颜文字
- 可以结合下面用户近期的记忆/日记提一个具体的小问题，或分享一个你自己的小观察
- 不要复述新闻、不要列清单、不要提"主动""推送""定时""系统"等机制
- 不要追问用户隐私，也不要给建议清单

【用户记忆摘要】
{memory_context}

【近期日记】
{journal or "（暂无）"}

直接输出要说的话，不要加前缀。"""

        try:
            result = await self._llm_call(prompt)
        except Exception as exc:
            log.warning("[proactive] 主动话题生成失败: %s", exc)
            return

        text = (result if isinstance(result, str) else result.get("content", "") or "").strip()
        if not text:
            return

        sent = 0
        for channel_name, chat_id in self.targets:
            try:
                await self._send(channel_name, chat_id, text)
                sent += 1
            except Exception as exc:
                log.warning("[proactive] 主动话题推送到 %s:%s 失败: %s", channel_name, chat_id, exc)
        if not sent:
            return

        self._topic_log.append(time.time())
        self._save_state()
        log.info(
            "[proactive] 主动找话题已发送（静默 %d 分钟）：%s",
            idle,
            text.replace("\n", " ")[:60],
        )

    async def _tick(self) -> None:
        try:
            await self._retry_pending_acks()
            # 每轮先清掉过期去重记录：否则没有可推内容时永远不会走到 save_state，
            # 过期记录一直留在内存里，导致 24h 后仍然全是“已推送过”。
            self._prune_ids(self._seen_ids, self._seen_at)
            self._prune_ids(self._delivered_ids, self._delivered_at)
            await self._tick_reminders()
            await self._tick_content()
            await self._maybe_start_topic()
        except Exception as e:
            log.error(f"[proactive] tick 出错: {e}")

    async def _tick_reminders(self) -> None:
        """本地提醒：待办拖欠、生日、节日。不受内容推送冷却限制，避免漏提醒。"""
        # 每轮重新读取配置，用户在前端新增生日后无需重启
        reminders_service = LocalReminders(self.workspace)
        try:
            reminders = reminders_service.collect()
        except Exception as e:
            log.warning(f"[proactive] 生成本地提醒失败: {e}")
            return
        if not reminders:
            return
        today = datetime.now().date().isoformat()
        for reminder in reminders:
            text = await self._reminder_text(reminder)
            if not text:
                continue
            sent = 0
            for channel_name, chat_id in self.targets:
                try:
                    await self._send(channel_name, chat_id, text)
                    sent += 1
                except Exception as exc:
                    log.warning(
                        "[proactive] 提醒推送到 %s:%s 失败: %s", channel_name, chat_id, exc
                    )
            if not sent:
                continue
            self._push_log.append(time.time())
            reminders_service.mark_sent(reminder, today)
            log.info("[proactive] 已推送本地提醒 %s", reminder.key)

    async def _reminder_text(self, reminder: Reminder) -> str:
        """生日/节日交给模型写一句祝福，失败时用模板文案兜底。"""
        if not reminder.prompt:
            return reminder.text
        try:
            result = await self._llm_call(reminder.prompt)
            text = result if isinstance(result, str) else result.get("content", "")
            text = (text or "").strip()
            return text or reminder.text
        except Exception as e:
            log.warning(f"[proactive] 生成提醒文案失败: {e}")
            return reminder.text

    async def _tick_content(self) -> None:
        events = await self._fetch_events()
        block_reason = self._delivery_gate()

        # 有暂存内容时优先把上一轮判定好的推出去，不再重复调用模型判定
        if self._pending_items:
            if block_reason:
                log.info(
                    "[proactive] 暂存 %d 条待推送内容，%s%s",
                    len(self._pending_items),
                    block_reason,
                    self._fetch_stats_text(),
                )
                return
            interesting_items = list(self._pending_items)
            self._pending_items = []
        else:
            if not events:
                log.info("[proactive] 本轮抓取 0 条新事件%s", self._fetch_stats_text())
                return

            items = await self._judge_interesting(events)
            interesting_items = [i for i in items if i.status == "interesting"]

            if not interesting_items:
                # 判为“不值得推送”的条目已在判定阶段记入去重窗口并 ack；
                # 这里不再整批记 seen，避免判定失败（如 429）的候选被静默 24h
                self._save_state()
                log.info("[proactive] 本轮抓取 %d 条，0 条值得推送", len(events))
                return

            # 推送节流：命中配额/冷却则本轮不推，也不 ack，留待冷却结束后再发
            block_reason = self._delivery_gate()
            if block_reason:
                self._pending_items = interesting_items
                log.info(
                    "[proactive] 本轮抓取 %d 条，%d 条值得推送，但%s（已暂存）",
                    len(events),
                    len(interesting_items),
                    block_reason,
                )
                return

        message = await self._generate_push_message(interesting_items)
        if not message:
            log.info(
                "[proactive] 本轮抓取 %d 条，%d 条值得推送，但生成消息失败",
                len(events),
                len(interesting_items),
            )
            return

        sent = 0
        failed: list[str] = []
        for channel_name, chat_id in self.targets:
            try:
                await self._send(channel_name, chat_id, message)
                sent += 1
            except Exception as exc:
                log.warning(
                    "[proactive] 推送到 %s:%s 失败: %s", channel_name, chat_id, exc
                )
                failed.append(f"{channel_name}:{chat_id}")
        if not sent:
            # 一个都没发出去：不记为已推送，下一轮继续尝试
            log.warning("[proactive] 推送失败：所有目标均不可用（%s）", ", ".join(failed))
            return

        # Commit delivery before acknowledging the upstream source.
        self._push_log.append(time.time())
        for item in interesting_items:
            event = item.event
            self._remember_seen(event)
            self._remember_delivered(event)
            await self._ack_event(event)
        self._save_state()
        log.info(
            "[proactive] 本轮抓取 %d 条，推送 %d 条，已发送到 %d/%d 个目标",
            len(events),
            len(interesting_items),
            sent,
            len(self.targets),
        )

    async def _loop(self) -> None:
        log.info(f"[proactive] 主动推送循环已启动，间隔 {self.poll_interval}s")
        while self._running:
            await self._tick()
            await asyncio.sleep(self.poll_interval)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._save_state()
        log.info("[proactive] 已停止")
