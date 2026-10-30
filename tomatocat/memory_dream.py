"""每晚记忆整固（dream）。

思路参考 Claude Code 的 Auto Dream 与 akashic 的 MemoryOptimizer：
- 触发需要两道门：距上次整固满 N 小时，且期间积累足够的对话；
- 一次 LLM 调用同时完成 MEMORY.md 的拉齐（去重 / 冲突消解 / 相对日期转绝对 /
  过期条目清理 / 归纳洞察）和向量记忆的合并与取代决策；
- MEMORY.md 写入前由 update_memory_md 保留版本快照；向量记忆先标记 superseded，
  保留 30 天后由整固流程顺带物理归档，期间可回滚、可审计。

与每 8 轮一次的 consolidation 的分工：
- consolidation 负责「把新碎片合并进画像」，高频、增量；
- dream 负责「把整份画像和索引拉齐」，低频、全局。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

# 整固失败后的冷却时间：避免后台循环每次检查都重复付出一次模型调用
_FAILURE_COOLDOWN = timedelta(hours=1)

# MEMORY.md 参与整固的最大字符数；超过则跳过，避免截断导致尾部记忆被静默丢弃
_MAX_MEMORY_CHARS = 8000

# 被取代记忆的保留天数，超过后由整固顺带物理归档
_SUPERSEDED_TTL_DAYS = 30

_DREAM_SYSTEM = (
    "你是番茄猫的记忆整固模块，正在做类似睡眠中整理记忆的「做梦」："
    "把零散、重复、互相矛盾的记忆拉齐成一份自洽的长期画像。"
    "只依据给定材料，不编造用户没说过的事实。"
)

_DREAM_PROMPT = """\
今日日期：{today}

你的任务分两部分：先重写「长期记忆」，再对「向量记忆候选」做去重与取代。

## 一、重写长期记忆（memory_md）

规则：
1. 合并重复表达。同一方向的偏好合并成一句方向性陈述，不要堆砌同类条目。
2. 前后矛盾时以更晚、更具体的事实为准；被取代的旧描述直接删除，不要保留「旧→新」痕迹。
3. 「昨天 / 最近 / 这周 / 目前」这类相对时间和瞬时状态：
   - 能转成绝对日期的转成绝对日期；
   - 已经失效或只是一次性事件的，直接删掉。
   规律性习惯（每周、每天）可以保留。
4. 只保留用户本人明确表达过的内容；公共知识、作品简介、百科内容、助手建议一律不写。
5. 删除时效性数字、一次性事件复盘、受时间限定词包裹的临时状态。
6. 「用户明确要求长期记住」的内容保持完整连贯，可以比普通条目更长。
7. 不要新增用户没说过的事实。insights 只能是对已有记忆的归纳。
8. 保持结构：
   `# 用户长期记忆`
   `## 用户事实`
   `## 用户偏好`
   `## 关键记忆`
9. 直接输出完整的新档案正文（放在 JSON 的 memory_md 字段里），不要额外解释。

## 二、向量记忆去重 / 取代（vector_ops）

候选条目以 `[id] (类型) 摘要` 列出，近重复对由本地向量相似度检出。
只能使用候选中真实出现过的 id，拿不准就留空数组，宁可少动也不要误删。

- merge：同一事实的多种说法 → 保留信息最全的一条（keep_id），其余放 drop_ids，
  并给出合并后的单句摘要 summary（不超过 60 字，仍以「用户」为主语）。
- supersede：旧事实已被新事实取代 → 旧 id 放进 ids。
- 不要对 merge 的 keep_id 再做 supersede。

## 三、输出格式

严格输出 JSON（不要包裹代码块以外的内容，也不要在 JSON 前后加解释）：
{{
  "memory_md": "完整的新长期记忆正文",
  "vector_ops": [
    {{"op": "merge", "keep_id": "abc", "drop_ids": ["def"], "summary": "用户……", "reason": "同义重复"}},
    {{"op": "supersede", "ids": ["ghi"], "reason": "已被更晚的偏好取代"}}
  ],
  "insights": ["对用户的一两句新认识"]
}}

---
当前长期记忆（MEMORY.md）：
{memory}

待整合记忆（PENDING.md）：
{pending}

最近对话日记（可用于回溯验证，不要逐条复述）：
{journal}

向量记忆候选：
{candidates}

本地检出的语义近重复对：
{pairs}
"""


def _trim(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "……（已截断）"


def _count_items(text: str) -> int:
    return sum(
        1 for line in (text or "").splitlines() if line.strip().startswith(("- ", "* "))
    )


def _extract_json(text: str) -> dict[str, Any] | None:
    """从 LLM 回复中提取 JSON 对象，兼容代码块包裹与前后废话。"""
    if not text:
        return None
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        body = lines[1:]
        if body and body[-1].strip().startswith("```"):
            body = body[:-1]
        stripped = "\n".join(body).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(stripped[start:end + 1])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _memory_is_healthy(old: str, new: str) -> bool:
    """防止模型把长期记忆写成空壳或大幅删光。"""
    new = (new or "").strip()
    if len(new) < 10 or not new.startswith("#"):
        return False
    old_count = _count_items(old)
    new_count = _count_items(new)
    if old_count >= 4 and new_count < max(2, int(old_count * 0.4)):
        return False
    return True


@dataclass
class DreamResult:
    status: str = "skipped"  # completed / skipped / busy / failed
    reason: str = ""
    memory_chars_before: int = 0
    memory_chars_after: int = 0
    merged: int = 0
    superseded: int = 0
    archived: int = 0
    insights: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.merged > 0 or self.superseded > 0 or (
            self.memory_chars_after != self.memory_chars_before
        )

    def summary_line(self) -> str:
        if self.status == "completed":
            parts = [f"长期记忆 {self.memory_chars_before}→{self.memory_chars_after} 字"]
            if self.merged:
                parts.append(f"合并 {self.merged} 组")
            if self.superseded:
                parts.append(f"取代 {self.superseded} 条")
            if self.archived:
                parts.append(f"归档 {self.archived} 条")
            if self.insights:
                parts.append(f"新洞察 {len(self.insights)} 条")
            return "，".join(parts)
        if self.status == "busy":
            return "已有整固正在进行"
        if self.status == "failed":
            return f"整固失败：{self.reason}"
        return self.reason or "还不需要整固"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "changed": self.changed,
            "memory_chars_before": self.memory_chars_before,
            "memory_chars_after": self.memory_chars_after,
            "merged": self.merged,
            "superseded": self.superseded,
            "archived": self.archived,
            "insights": list(self.insights),
            "summary": self.summary_line(),
        }


class MemoryDreamer:
    """拉齐长期画像与向量记忆的整固器，只依赖文件记忆层和向量存储。"""

    def __init__(
        self,
        file_memory: Any,
        vec_store: Any,
        llm_call: Callable[[str], Awaitable[str]],
        embedder: Any = None,
        *,
        interval_hours: int = 24,
        min_turns: int = 5,
        recent_days: int = 7,
        recent_limit: int = 80,
        similarity_threshold: float = 0.86,
    ) -> None:
        self._file = file_memory
        self._vec = vec_store
        self._llm_call = llm_call
        self._embedder = embedder
        self._interval_hours = max(1, int(interval_hours))
        self._min_turns = max(1, int(min_turns))
        self._recent_days = max(1, int(recent_days))
        self._recent_limit = max(10, int(recent_limit))
        self._similarity_threshold = similarity_threshold
        self._lock = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        return self._lock.locked()

    def should_run(self) -> bool:
        state = self._file.read_dream_state()
        failed = self._parse_last_dream(state.get("last_failed_at"))
        # 失败后先冷静一段时间，避免每次检查都重跑一次大模型调用
        if failed is not None and datetime.now() - failed < _FAILURE_COOLDOWN:
            return False
        last = self._parse_last_dream(state.get("last_dream_at"))
        turns = self._file.count_journal_entries_since(last)
        if turns < self._min_turns:
            return False
        if last is None:
            return True
        return datetime.now() - last >= timedelta(hours=self._interval_hours)

    @staticmethod
    def _parse_last_dream(raw: Any) -> datetime | None:
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(str(raw))
        except Exception:
            return None
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone().replace(tzinfo=None)
        return parsed

    async def run(self, force: bool = False) -> DreamResult:
        if not force and not self.should_run():
            # 未到整固时机也顺带归档超期的被取代记忆，避免长期不整固时无限堆积
            archived = self._archive_superseded()
            result = DreamResult(
                status="skipped", reason="未到整固时机", archived=len(archived)
            )
            if archived:
                self._write_dream_log(result, archived)
            return result
        if self._lock.locked():
            return DreamResult(status="busy", reason="已有整固正在进行")
        async with self._lock:
            # 归档与整固成败无关，先于模型调用执行，失败/跳过时也能清理
            archived = self._archive_superseded()
            try:
                result = await self._run(archived)
            except Exception as exc:
                logger.exception("[dream] 记忆整固异常")
                # 与解析失败一致：记录失败时刻，避免后台循环每轮都重试一次
                self._record_state("failed", f"整固异常：{str(exc)[:200]}")
                result = DreamResult(
                    status="failed", reason=str(exc), archived=len(archived)
                )
            if result.status == "completed" or archived:
                self._write_dream_log(result, archived)
            return result

    def _archive_superseded(self) -> list[Any]:
        """物理归档超期的被取代记忆；失败只告警，不影响整固主流程。"""
        try:
            return self._vec.prune_superseded(_SUPERSEDED_TTL_DAYS)
        except Exception as exc:
            logger.warning("[dream] 归档被取代记忆失败: %s", exc)
            return []

    async def _run(self, archived: list[Any]) -> DreamResult:
        memory = self._file.get_memory_md()
        pending = self._file.get_pending()
        journal = self._file.get_recent_journal(self._recent_days)

        candidates: dict[str, Any] = {}
        for item in self._vec.get_recent(self._recent_days, self._recent_limit):
            candidates[item.id] = item
        pairs = self._vec.find_similar_pairs(threshold=self._similarity_threshold)
        for left, right, _ in pairs:
            candidates.setdefault(left.id, left)
            candidates.setdefault(right.id, right)

        if not _count_items(memory) and not pending.strip() and not journal.strip():
            self._record_state("skipped", "没有可整固的记忆")
            return DreamResult(
                status="skipped", reason="没有可整固的记忆", archived=len(archived)
            )

        # 整固会把 MEMORY.md 全文回写；超长时截断输入会静默丢掉尾部记忆，
        # 因此宁可跳过并提示人工整理，也不做有损重写
        if len(memory) > _MAX_MEMORY_CHARS:
            reason = (
                f"记忆画像已有 {len(memory)} 字，超过整固上限 {_MAX_MEMORY_CHARS} 字，"
                "本次跳过以免截断丢失，请先精简 MEMORY.md"
            )
            logger.warning("[dream] %s", reason)
            self._record_state("skipped", reason)
            return DreamResult(
                status="skipped",
                reason=reason,
                memory_chars_before=len(memory),
                memory_chars_after=len(memory),
                archived=len(archived),
            )

        prompt = _DREAM_PROMPT.format(
            today=datetime.now().strftime("%Y-%m-%d"),
            memory=_trim(memory, _MAX_MEMORY_CHARS) or "（空）",
            pending=_trim(pending, 2000) or "（无新内容）",
            journal=_trim(journal, 2500) or "（近几天没有对话记录）",
            candidates=self._render_candidates(candidates),
            pairs=self._render_pairs(pairs),
        )

        raw = await self._llm_call(prompt)
        decision = _extract_json(raw)
        if not decision:
            snippet = " ".join((raw or "").split())[:200]
            logger.warning(
                "[dream] LLM 未返回可解析的 JSON（长度=%d）：%s",
                len(raw or ""),
                snippet or "（空响应）",
            )
            self._record_state("failed", "LLM 返回无法解析")
            return DreamResult(
                status="failed", reason="LLM 返回无法解析", archived=len(archived)
            )

        result = DreamResult(
            status="completed",
            memory_chars_before=len(memory),
            archived=len(archived),
        )

        new_memory = str(decision.get("memory_md") or "").strip()
        if new_memory and _memory_is_healthy(memory, new_memory):
            if new_memory.strip() != memory.strip():
                self._file.update_memory_md(new_memory)
            result.memory_chars_after = len(new_memory)
        elif new_memory:
            logger.warning("[dream] 新画像疑似异常（条目骤减或结构损坏），保留原 MEMORY.md")
            result.reason = "新画像被护栏拦截，仅处理向量记忆"
            result.memory_chars_after = result.memory_chars_before
        else:
            result.memory_chars_after = result.memory_chars_before

        ops = decision.get("vector_ops")
        if isinstance(ops, list):
            merged, superseded = await self._apply_vector_ops(ops, candidates)
            result.merged = merged
            result.superseded = superseded

        insights = decision.get("insights")
        if isinstance(insights, list):
            result.insights = [
                str(item).strip()[:120] for item in insights if str(item).strip()
            ][:5]

        self._record_state(result.status, result.summary_line())
        return result

    # ── 输入渲染 ──────────────────────────────────────────────

    @staticmethod
    def _render_candidates(candidates: dict[str, Any]) -> str:
        if not candidates:
            return "（无候选）"
        lines = []
        for item in list(candidates.values())[:60]:
            summary = _trim(item.summary, 120)
            lines.append(f"- [{item.id}] ({item.memory_type}) {summary}")
        return "\n".join(lines)

    @staticmethod
    def _render_pairs(pairs: list[tuple[Any, Any, float]]) -> str:
        if not pairs:
            return "（无）"
        lines = []
        for left, right, similarity in pairs[:15]:
            lines.append(
                f"- [{left.id}] {_trim(left.summary, 60)} "
                f"≈ [{right.id}] {_trim(right.summary, 60)} (相似度 {similarity:.2f})"
            )
        return "\n".join(lines)

    # ── 应用向量操作 ──────────────────────────────────────────

    async def _apply_vector_ops(
        self,
        ops: list[Any],
        candidates: dict[str, Any],
    ) -> tuple[int, int]:
        merged = 0
        superseded = 0

        for op in ops:
            if not isinstance(op, dict):
                continue
            kind = str(op.get("op") or "").strip().lower()
            reason = str(op.get("reason") or "").strip()[:200]

            if kind == "supersede":
                raw_ids = op.get("ids")
                ids = [str(i) for i in raw_ids] if isinstance(raw_ids, list) else []
                valid = [i for i in ids if i in candidates]
                superseded += self._vec.mark_superseded(valid, reason=reason)

            elif kind == "merge":
                keep_id = str(op.get("keep_id") or "")
                raw_drops = op.get("drop_ids")
                drop_ids = (
                    [str(i) for i in raw_drops] if isinstance(raw_drops, list) else []
                )
                summary = _trim(str(op.get("summary") or ""), 120)
                if keep_id not in candidates or not summary or not drop_ids:
                    continue

                embedding = None
                if self._embedder is not None and summary != candidates[keep_id].summary:
                    try:
                        embedding = await self._embedder.embed(summary)
                    except Exception as exc:
                        logger.warning("[dream] 合并摘要重新嵌入失败，跳过该组合并: %s", exc)
                        continue
                if not self._vec.update_summary(keep_id, summary, embedding):
                    continue

                valid_drops = [
                    i for i in drop_ids if i in candidates and i != keep_id
                ]
                superseded += self._vec.mark_superseded(
                    valid_drops,
                    superseded_by=keep_id,
                    reason=reason or "合并进更完整的条目",
                )
                merged += 1

        return merged, superseded

    # ── 记录 ─────────────────────────────────────────────────

    def _write_dream_log(
        self, result: DreamResult, archived_items: list[Any] | None = None
    ) -> None:
        # 跳过/失败时可能只有归档动作，此时不输出无意义的 0 → 0 字
        lines = (
            [f"- 长期记忆: {result.memory_chars_before} → {result.memory_chars_after} 字"]
            if result.status == "completed"
            else []
        )
        if result.merged:
            lines.append(f"- 合并向量记忆: {result.merged} 组")
        if result.superseded:
            lines.append(f"- 标记取代: {result.superseded} 条")
        if result.archived:
            lines.append(f"- 归档被取代记忆: {result.archived} 条")
            # 物理删除后无法再追溯，留一份被删条目的摘要明细
            for item in (archived_items or [])[:20]:
                lines.append(
                    f"  - [{item.id}] ({item.memory_type}) {_trim(item.summary, 60)}"
                )
            if len(archived_items or []) > 20:
                lines.append(f"  - …其余 {len(archived_items) - 20} 条略")
        if result.insights:
            lines.append("- 新洞察: " + "；".join(result.insights))
        if result.reason:
            lines.append(f"- 备注: {result.reason}")
        try:
            self._file.append_dream_log("\n".join(lines))
        except Exception as exc:
            logger.warning("[dream] 写入整固日志失败: %s", exc)

    def _record_state(self, status: str, summary: str) -> None:
        try:
            updates: dict[str, Any] = {
                "last_status": status,
                "last_summary": summary,
            }
            now = datetime.now().isoformat(timespec="seconds")
            if status == "completed":
                updates["last_dream_at"] = now
            elif status == "failed":
                # 失败不占用整固时间额度，但要记录失败时刻用于冷却
                updates["last_failed_at"] = now
            self._file.write_dream_state(**updates)
        except Exception as exc:
            logger.warning("[dream] 写入整固状态失败: %s", exc)


class MemoryDreamLoop:
    """后台检查循环：定期看是否满足整固条件，满足才真正调用模型。"""

    def __init__(
        self,
        dreamer: MemoryDreamer,
        check_interval_seconds: int = 1800,
        initial_delay_seconds: int = 300,
    ) -> None:
        self._dreamer = dreamer
        self._check_interval = max(60, int(check_interval_seconds))
        self._initial_delay = max(0, int(initial_delay_seconds))
        self._running = False
        self._task: asyncio.Task | None = None

    async def run(self) -> None:
        self._running = True
        self._task = asyncio.current_task()
        logger.info(
            "[dream] 整固循环已启动，检查间隔=%ds，首次延迟=%ds",
            self._check_interval,
            self._initial_delay,
        )
        await asyncio.sleep(self._initial_delay)
        while self._running:
            try:
                result = await self._dreamer.run()
                if result.status == "completed":
                    logger.info("[dream] 整固完成: %s", result.summary_line())
            except Exception:
                logger.exception("[dream] 整固循环异常")
            await asyncio.sleep(self._check_interval)

    def stop(self) -> None:
        self._running = False
        # 取消尚在休眠的循环任务，避免关闭事件循环时留下 pending task
        task = self._task
        if task is not None and not task.done():
            task.cancel()
