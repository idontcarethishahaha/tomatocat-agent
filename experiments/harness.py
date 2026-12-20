"""离线可复现实验：双时间尺度好感度 × 记忆机制的消融回放。

设计目标
--------
不依赖真实 LLM、网络、config.toml，也不需要任何 API 密钥：
- ``HashingEmbedder``：用稳定哈希把文本映射成确定性词袋向量，模拟 embedding
  语义空间（同义/近义文本余弦相似度高，无关文本接近 0）。
- 对话与互动由固定脚本 ``SCENARIO`` 驱动，时间用虚拟时钟按天推进。
- 记忆整固 ``dream_pass`` 用确定性策略替代 LLM：同主题（fact_key）以更晚说法
  为准、语义近重复合并。与生产 dream 的 vector_ops 语义对齐，只是不需要模型。

模拟假设（论文引用时需注明，均已写入 run.json 的 assumptions）
------------------------------------------------------------
1. 用户提问命中记忆时视为"被理解"，当天闲聊事件的关系增益 ×1.6。
2. 记忆写入内容由脚本给定（fact_key / 情绪强度），本实验不评估抽取模型质量。
3. embedding 调用与提示注入用字符数计量，作为 token 成本的单调代理。
4. 关系值/心情演化复用生产 ``tomatocat.affection``，参数未做任何改动。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from tomatocat.affection import AffectionModel, stage_of
from tomatocat.memory2.retriever import Retriever
from tomatocat.memory2.store import VectorMemoryStore

VEC_DIM = 256
SIM_DAYS = 30
BASE_TS = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc).timestamp()
# 该阈值是针对 HashingEmbedder 的词袋空间标定的，与生产真实 embedding 下的 0.86 不可直接对比
DUP_THRESHOLD = 0.55

ASSUMPTIONS = [
    "命中记忆的当天闲聊事件关系增益 ×1.6（模拟『被理解』的正反馈）",
    "记忆写入内容由脚本给定，不评估抽取模型质量",
    "成本以字符数计量，作为 token 成本的单调代理",
    "好感度演化复用生产 AffectionModel 参数，未做改动",
    "dream 用确定性策略替代 LLM（同主题取更晚说法 + 语义近重复合并）",
]


# ── 确定性 embedding ─────────────────────────────────────────


_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[a-zA-Z0-9_]+")


def _tokens(text: str) -> list[str]:
    """中文按字符 + bigram、英文按词切分，保证重叠文本有一定相似度。"""
    out: list[str] = []
    for chunk in _TOKEN_RE.findall(text.lower()):
        if "\u4e00" <= chunk[0] <= "\u9fff":
            out.extend(chunk)
            out.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
        else:
            out.append(chunk)
    return out


def _seed_of(token: str, seed: int) -> int:
    digest = hashlib.blake2b(f"{seed}:{token}".encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % (2**32)


class HashingEmbedder:
    """确定性词袋哈希向量；接口与生产 Embedder 对齐（embed / embed_batch）。"""

    def __init__(self, dim: int = VEC_DIM, seed: int = 20260101) -> None:
        self.dim = dim
        self.seed = seed
        self.calls = 0
        self.chars = 0

    def _vec(self, text: str) -> list[float]:
        vec = np.zeros(self.dim, dtype=np.float32)
        for token, count in Counter(_tokens(text)).items():
            rng = np.random.default_rng(_seed_of(token, self.seed))
            vec += rng.standard_normal(self.dim, dtype=np.float32) * (
                1.0 + math.log(count)
            )
        norm = float(np.linalg.norm(vec))
        if norm:
            vec /= norm
        self.calls += 1
        self.chars += len(text)
        return vec.tolist()

    async def embed(self, text: str) -> list[float]:
        return self._vec(text)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


# ── 场景脚本 ─────────────────────────────────────────────────


@dataclass(frozen=True)
class Fact:
    day: int
    key: str
    summary: str
    memory_type: str = "preference"
    emotion: int = 0
    repeat_days: tuple[int, ...] = ()


@dataclass(frozen=True)
class Probe:
    day: int
    question: str
    key: str
    kind: str = "recall"  # recall / conflict


FACTS: tuple[Fact, ...] = (
    Fact(1, "home", "用户住在杭州，习惯了南方的潮湿天气", "profile", 3),
    Fact(1, "food", "用户最喜欢吃番茄炒蛋，觉得这是家的味道", "preference", 8),
    Fact(2, "drink", "用户喜欢喝美式咖啡，不加糖", "preference", 5, (8,)),
    Fact(2, "music", "用户喜欢周杰伦的歌，尤其是早期的专辑", "preference", 6),
    Fact(3, "cat", "用户养了一只橘猫，名字叫团子", "preference", 9),
    Fact(3, "major", "用户是软件工程专业的学生，正在做毕业设计", "profile", 4),
    Fact(4, "weather", "用户喜欢下雨天，觉得雨声让人放松", "preference", 5),
    Fact(5, "exam", "用户上周考试周连续熬夜，感觉很累", "event", 7),
    Fact(6, "coriander", "用户完全不能接受香菜的味道", "preference", 6),
    Fact(7, "matcha", "用户喜欢抹茶味的甜点，不太喜欢太甜的", "preference", 4),
    Fact(8, "pomodoro", "用户的番茄钟习惯是工作二十五分钟休息五分钟", "procedure", 2),
    Fact(9, "sleep", "用户习惯晚上十一点前睡觉，不喜欢熬夜", "preference", 5),
    Fact(10, "defense", "用户的项目答辩顺利通过，心情很好", "event", 9),
    Fact(11, "run", "用户喜欢跑步，每周会跑三次五公里", "preference", 5, (15,)),
    Fact(12, "drink", "用户喜欢喝美式咖啡，每天早上都要来一杯", "preference", 5),
    Fact(13, "movie", "用户喜欢看科幻电影，最爱星际穿越", "preference", 6),
    Fact(14, "friend", "用户和朋友因为小事吵架，后来和好了", "event", 6),
    Fact(15, "clean", "用户有轻微的洁癖，桌面一定要整齐", "preference", 4),
    Fact(16, "food", "用户最喜欢吃番茄炒蛋，一个人也会做来吃", "preference", 8),
    Fact(17, "birthday", "用户生日收到了一只马克杯，很开心", "event", 8),
    Fact(18, "book", "用户喜欢读悬疑小说，最近在看东野圭吾", "preference", 5),
    Fact(19, "run", "用户膝盖受伤了，暂时不能跑步，改成了游泳", "preference", 7),
    Fact(20, "drink", "用户现在改喝茶了，基本不喝咖啡", "preference", 6),
    Fact(21, "cat_sick", "用户的猫团子生病了，带去看了医生", "event", 8),
    Fact(22, "style", "用户喜欢简约风格的衣服，讨厌花哨的图案", "preference", 4),
    Fact(23, "review", "用户习惯每周日晚上复盘这一周的计划", "procedure", 3),
    Fact(24, "travel", "用户想去日本旅行，特别是京都", "preference", 5),
    Fact(25, "praise", "用户被老师表扬了，说毕设思路清晰", "event", 7),
    Fact(26, "work", "用户希望毕业后做后端开发，不想做纯前端", "profile", 5),
    Fact(27, "tea", "用户喜欢喝乌龙茶，觉得比绿茶更香", "preference", 4),
    Fact(28, "tired", "用户最近睡眠不好，白天有点没精神", "event", 6),
)

PROBES: tuple[Probe, ...] = (
    Probe(3, "我最喜欢吃什么菜来着？", "food"),
    Probe(4, "我平时喝什么咖啡？", "drink"),
    Probe(5, "我家的猫叫什么名字？", "cat"),
    Probe(6, "我是什么专业的？", "major"),
    Probe(7, "我喜欢什么样的天气？", "weather"),
    Probe(8, "我考试周过得怎么样？", "exam"),
    Probe(9, "我能接受香菜吗？", "coriander"),
    Probe(10, "我喜欢什么口味的甜点？", "matcha"),
    Probe(11, "我的番茄钟是怎么设置的？", "pomodoro"),
    Probe(12, "我一般几点睡觉？", "sleep"),
    Probe(13, "我答辩结果如何？", "defense"),
    Probe(15, "我喜欢跑步吗？", "run"),
    Probe(16, "我每天早上的习惯是什么？", "drink"),
    Probe(17, "我喜欢看什么类型的电影？", "movie"),
    Probe(18, "我和朋友吵架了吗？", "friend"),
    Probe(19, "我有什么洁癖？", "clean"),
    Probe(20, "我一个人会做什么吃的？", "food"),
    Probe(21, "我生日收到了什么？", "birthday"),
    Probe(22, "我喜欢看什么书？", "book"),
    Probe(24, "我现在还跑步吗？", "run", "conflict"),
    Probe(25, "我平时喝什么？", "drink", "conflict"),
    Probe(26, "我家团子怎么了？", "cat_sick"),
    Probe(27, "我喜欢什么风格的衣服？", "style"),
    Probe(28, "我每周日晚上做什么？", "review"),
    Probe(29, "我想去哪里旅行？", "travel"),
    Probe(30, "我毕业后想做什么工作？", "work"),
)


def facts_on(day: int) -> list[Fact]:
    """当天需要写入的记忆（含重复提及，用于强化计数）。"""
    out: list[Fact] = []
    for fact in FACTS:
        if fact.day == day or day in fact.repeat_days:
            out.append(fact)
    return out


def day_events(day: int) -> list[tuple[str, float]]:
    """当天的互动事件（kind, 名义基础增益）。第 4、17 天完全断联，用于观察衰减。"""
    if day in (4, 17):
        return []
    events: list[tuple[str, float]] = [("chat", 1.5)]
    if day % 3 == 0:
        events.append(("gomoku", 3.0))
    if day % 5 == 0:
        events.append(("journal", 2.0))
    return events


# ── 记忆整固（无 LLM 的确定性替代）──────────────────────────


def dream_pass(store: VectorMemoryStore) -> list[dict[str, Any]]:
    """同主题以更晚说法为准，再合并语义近重复。返回操作明细。"""
    ops: list[dict[str, Any]] = []

    grouped: dict[str, list] = defaultdict(list)
    for item in store.get_all(limit=1000):
        key = (item.extra or {}).get("fact_key")
        if key:
            grouped[key].append(item)

    for key, group in grouped.items():
        if len(group) <= 1:
            continue
        group.sort(key=lambda it: it.created_at)
        keep = group[-1]
        drop_ids = [it.id for it in group[:-1]]
        changed = store.mark_superseded(
            drop_ids, superseded_by=keep.id, reason="同主题记忆以更晚说法为准"
        )
        ops.append({"op": "supersede", "key": key, "keep": keep.id, "dropped": changed})

    for left, right, sim in store.find_similar_pairs(threshold=DUP_THRESHOLD, limit=20):
        keep, drop = (left, right) if len(left.summary) >= len(right.summary) else (right, left)
        changed = store.mark_superseded(
            [drop.id], superseded_by=keep.id, reason=f"语义近重复 {sim:.2f}"
        )
        if changed:
            ops.append({"op": "merge", "keep": keep.id, "dropped": changed, "sim": round(sim, 3)})

    return ops


# ── 消融配置与回放 ───────────────────────────────────────────


@dataclass(frozen=True)
class RunSpec:
    name: str
    label: str
    bond: bool = True
    dream: bool = True
    memory: bool = True


CONFIGS: tuple[RunSpec, ...] = (
    RunSpec("full", "完整系统"),
    RunSpec("no_bond", "去掉 bond 加权", bond=False),
    RunSpec("no_dream", "去掉 dream 整固", dream=False),
    RunSpec("no_memory", "无记忆基线", memory=False),
)


STAGE_ORDER: tuple[str, ...] = ("陌生", "眼熟", "亲近", "熟络", "默契", "心灵相通")


def stage_index(relationship: float) -> int:
    """阶段序号，0=陌生 … 5=心灵相通，用于画阶段迁移图。"""
    return STAGE_ORDER.index(stage_of(relationship))


@dataclass
class RunResult:
    spec: RunSpec
    top_k: int
    metrics: dict[str, Any] = field(default_factory=dict)
    daily: list[dict[str, Any]] = field(default_factory=list)
    probes: list[dict[str, Any]] = field(default_factory=list)
    dream_ops: int = 0


async def run_config(spec: RunSpec, top_k: int) -> RunResult:
    """回放 30 天，返回该配置在给定 top_k 下的全部指标与逐日序列。"""
    result = RunResult(spec=spec, top_k=top_k)

    with tempfile.TemporaryDirectory(prefix=f"tomato-sim-{spec.name}-") as tmp:
        tmp_dir = Path(tmp)
        model = AffectionModel.open(tmp_dir / "affection.json")
        store = (
            VectorMemoryStore(tmp_dir / "memory.db", vec_dim=VEC_DIM)
            if spec.memory
            else None
        )
        embedder = HashingEmbedder()
        retriever = (
            Retriever(store, embedder, top_k=top_k, score_threshold=0.0)
            if spec.memory and store is not None
            else None
        )

        inject_chars = 0
        total_gain = 0.0
        capped_events = 0
        dream_ops = 0

        # 每个 fact_key 的最新摘要，用于判定冲突题是否取到"更晚说法"
        latest_summary: dict[str, str] = {}

        for day in range(1, SIM_DAYS + 1):
            ts = BASE_TS + day * 86400

            if store is not None:
                for fact in facts_on(day):
                    embedding = await embedder.embed(fact.summary)
                    await store.add(
                        fact.memory_type,
                        fact.summary,
                        embedding=embedding,
                        emotional_weight=fact.emotion,
                        bond_snapshot=int(model.relationship) if spec.bond else 0,
                        extra={"fact_key": fact.key, "sim_day": day},
                        happened_at=datetime.fromtimestamp(ts, timezone.utc).isoformat(),
                        source_kind="sim",
                    )
                    latest_summary[fact.key] = fact.summary

            day_hit = False
            for probe in [p for p in PROBES if p.day == day]:
                row: dict[str, Any] = {
                    "day": day,
                    "question": probe.question,
                    "key": probe.key,
                    "kind": probe.kind,
                    "rank": None,
                    "hit": False,
                    "top1": "",
                    "ok": False,
                }
                if retriever is not None:
                    hits = await retriever.query(probe.question, limit=top_k)
                    inject_chars += len(retriever.build_inject_block(hits))
                    keys = [(h.item.extra or {}).get("fact_key") for h in hits]
                    if probe.key in keys:
                        row["rank"] = keys.index(probe.key) + 1
                        row["hit"] = True
                    if hits:
                        row["top1"] = hits[0].item.summary
                    if probe.kind == "recall":
                        row["ok"] = row["hit"]
                    else:
                        row["ok"] = (
                            bool(hits)
                            and (hits[0].item.extra or {}).get("fact_key") == probe.key
                            and hits[0].item.summary == latest_summary.get(probe.key)
                        )
                result.probes.append(row)
                if row["ok"]:
                    day_hit = True

            for kind, base in day_events(day):
                gain_base = base * (1.6 if (kind == "chat" and day_hit) else 1.0)
                delta = model.apply_event(gain_base, kind=kind, now=ts)
                total_gain += delta.gain
                if delta.capped:
                    capped_events += 1

            if store is not None and spec.dream and day % 7 == 0:
                dream_ops += len(dream_pass(store))

            result.daily.append(
                {
                    "day": day,
                    "relationship": round(model.state.relationship, 3),
                    "mood": round(model.state.mood, 3),
                    "stage": model.stage,
                    "stage_index": stage_index(model.state.relationship),
                }
            )

        recall_probes = [p for p in result.probes if p["kind"] == "recall"]
        conflict_probes = [p for p in result.probes if p["kind"] == "conflict"]

        def recall_at(k: int) -> float:
            if not recall_probes:
                return 0.0
            return sum(1 for p in recall_probes if p["rank"] and p["rank"] <= k) / len(recall_probes)

        active = store.count() if store is not None else 0
        superseded = store.count(status="superseded") if store is not None else 0
        dup_pairs = len(store.find_similar_pairs(threshold=DUP_THRESHOLD, limit=50)) if store else 0

        stage_changes = 0
        for prev, cur in zip(result.daily, result.daily[1:]):
            if prev["stage"] != cur["stage"]:
                stage_changes += 1

        result.metrics = {
            "config": spec.name,
            "label": spec.label,
            "top_k": top_k,
            "final_relationship": round(model.state.relationship, 2),
            "final_stage": model.stage,
            "final_mood": round(model.state.mood, 2),
            "total_gain": round(total_gain, 2),
            "capped_events": capped_events,
            "stage_changes": stage_changes,
            "recall@1": round(recall_at(1), 4),
            "recall@3": round(recall_at(3), 4),
            "recall@5": round(recall_at(5), 4),
            "conflict_acc": round(
                (sum(1 for p in conflict_probes if p["ok"]) / len(conflict_probes))
                if conflict_probes
                else 0.0,
                4,
            ),
            "mem_active_end": active,
            "mem_superseded_end": superseded,
            "dup_pairs_end": dup_pairs,
            "embed_calls": embedder.calls,
            "embed_chars": embedder.chars,
            "inject_chars": inject_chars,
            "cost_kchars": round((embedder.chars + inject_chars) / 1000.0, 2),
            "dream_ops": dream_ops,
        }
        result.dream_ops = dream_ops

        if store is not None:
            store.close()

    return result


async def run_all(top_k_grid: list[int]) -> list[RunResult]:
    results: list[RunResult] = []
    for spec in CONFIGS:
        for top_k in top_k_grid:
            results.append(await run_config(spec, top_k))
        print(f"[sim] {spec.label} 完成（top_k={top_k_grid}）")
    return results


def dump_json(results: list[RunResult], path: Path) -> None:
    payload = {
        "sim_days": SIM_DAYS,
        "vec_dim": VEC_DIM,
        "dup_threshold": DUP_THRESHOLD,
        "assumptions": ASSUMPTIONS,
        "facts": [
            {
                "day": f.day,
                "key": f.key,
                "summary": f.summary,
                "type": f.memory_type,
                "emotion": f.emotion,
                "repeat_days": list(f.repeat_days),
            }
            for f in FACTS
        ],
        "runs": [
            {
                "metrics": r.metrics,
                "daily": r.daily,
                "probes": r.probes,
            }
            for r in results
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


async def main() -> None:
    out_dir = Path(__file__).resolve().parent / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    top_k_grid = [1, 2, 3, 5, 8]
    results = await run_all(top_k_grid)
    dump_json(results, out_dir / "run.json")

    import csv

    fields = list(results[0].metrics.keys())
    with (out_dir / "metrics.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for r in results:
            writer.writerow(r.metrics)

    print(f"[sim] 已写出 {out_dir / 'metrics.csv'} 与 run.json")


if __name__ == "__main__":
    asyncio.run(main())
