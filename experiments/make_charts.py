"""把 experiments/results 下的实验数据画成论文可用图表。

输入：results/metrics.csv、results/run.json（由 harness.py 生成）
输出：results/fig_affection_curve.png
      results/fig_stage_timeline.png
      results/fig_metrics_table.png
      results/fig_cost_effect.png

只依赖 matplotlib，中文用系统自带字体（微软雅黑 / 黑体）兜底。
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

RESULT_DIR = Path(__file__).resolve().parent / "results"
CHART_K = 5  # 曲线类图表固定用 top_k=5 的这一次运行

STYLE = {
    "full": ("#E4572E", "完整系统"),
    "no_bond": ("#4C9F70", "去掉 bond 加权"),
    "no_dream": ("#3D5A80", "去掉 dream 整固"),
    "no_memory": ("#9A9A9A", "无记忆基线"),
}
STAGE_NAMES = ["陌生", "眼熟", "亲近", "熟络", "默契", "心灵相通"]


def _setup_font() -> None:
    candidates = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Arial Unicode MS"]
    available = {font.name for font in font_manager.fontManager.ttflist}
    chosen = next((name for name in candidates if name in available), None)
    if chosen:
        plt.rcParams["font.sans-serif"] = [chosen]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["figure.dpi"] = 140


def _load() -> tuple[list[dict], dict]:
    with (RESULT_DIR / "metrics.csv").open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    raw = json.loads((RESULT_DIR / "run.json").read_text(encoding="utf-8"))
    return rows, raw


def _daily_series(raw: dict, config: str, top_k: int) -> list[dict]:
    for run in raw["runs"]:
        m = run["metrics"]
        if m["config"] == config and m["top_k"] == top_k:
            return run["daily"]
    raise KeyError(f"未找到 {config} top_k={top_k} 的运行记录")


def plot_affection(raw: dict) -> Path:
    fig, ax = plt.subplots(figsize=(8, 4.6))
    for config, (color, label) in STYLE.items():
        daily = _daily_series(raw, config, CHART_K)
        ax.plot(
            [d["day"] for d in daily],
            [d["relationship"] for d in daily],
            color=color,
            linewidth=2,
            label=label,
        )
    ax.set_xlabel("模拟天数")
    ax.set_ylabel("长期关系值")
    ax.set_title(f"长期关系值随天数演化（top_k={CHART_K}）")
    ax.set_ylim(0, 100)
    ax.grid(alpha=0.25)
    ax.legend(frameon=False, fontsize=9)
    fig.tight_layout()
    out = RESULT_DIR / "fig_affection_curve.png"
    fig.savefig(out)
    plt.close(fig)
    return out


def plot_stages(raw: dict) -> Path:
    fig, ax = plt.subplots(figsize=(8, 4.6))
    for config, (color, label) in STYLE.items():
        daily = _daily_series(raw, config, CHART_K)
        ax.step(
            [d["day"] for d in daily],
            [d["stage_index"] for d in daily],
            where="post",
            color=color,
            linewidth=2,
            label=label,
        )
    ax.set_xlabel("模拟天数")
    ax.set_ylabel("关系阶段")
    ax.set_yticks(range(len(STAGE_NAMES)))
    ax.set_yticklabels(STAGE_NAMES)
    ax.set_title(f"关系阶段迁移（top_k={CHART_K}）")
    ax.grid(alpha=0.25)
    ax.legend(frameon=False, fontsize=9, loc="lower right")
    fig.tight_layout()
    out = RESULT_DIR / "fig_stage_timeline.png"
    fig.savefig(out)
    plt.close(fig)
    return out


def _row_at(rows: list[dict], config: str, top_k: int) -> dict:
    for row in rows:
        if row["config"] == config and int(row["top_k"]) == top_k:
            return row
    raise KeyError(f"未找到 {config} top_k={top_k}")


def plot_metrics_table(rows: list[dict]) -> Path:
    headers = ["配置", "关系值", "阶段", "Recall@1", "Recall@3", "冲突准确率", "活跃记忆", "成本(k字符)"]
    body = []
    for config, (_, label) in STYLE.items():
        r = _row_at(rows, config, CHART_K)
        body.append(
            [
                label,
                f"{float(r['final_relationship']):.1f}",
                r["final_stage"],
                f"{float(r['recall@1']):.2f}",
                f"{float(r['recall@3']):.2f}",
                f"{float(r['conflict_acc']):.2f}",
                r["mem_active_end"],
                f"{float(r['cost_kchars']):.2f}",
            ]
        )

    fig, ax = plt.subplots(figsize=(9.6, 2.6))
    ax.axis("off")
    table = ax.table(cellText=body, colLabels=headers, loc="center", cellLoc="center")
    table.auto_set_font_size(False)
    table.set_fontsize(9.5)
    table.scale(1, 1.7)
    for (row_idx, _), cell in table.get_celld().items():
        if row_idx == 0:
            cell.set_facecolor("#F3E9DC")
            cell.set_text_props(weight="bold")
    ax.set_title(f"消融实验结果汇总（30 天回放，top_k={CHART_K}）", fontsize=11, pad=12)
    fig.tight_layout()
    out = RESULT_DIR / "fig_metrics_table.png"
    fig.savefig(out)
    plt.close(fig)
    return out


def plot_cost_effect(rows: list[dict]) -> Path:
    fig, ax = plt.subplots(figsize=(7.4, 4.8))
    for config, (color, label) in STYLE.items():
        points = sorted(
            (float(r["cost_kchars"]), float(r["recall@3"]), int(r["top_k"]))
            for r in rows
            if r["config"] == config
        )
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        ax.plot(xs, ys, marker="o", color=color, linewidth=1.6, label=label)
        if config == "full":
            for x, y, k in points:
                ax.annotate(
                    f"k={k}",
                    (x, y),
                    textcoords="offset points",
                    xytext=(5, 6),
                    fontsize=7,
                    color=color,
                )
    ax.set_xlabel("累计成本（embedding + 注入字符，千字符）")
    ax.set_ylabel("Recall@3")
    ax.set_title("成本-效果曲线：记忆召回收益随成本的变化")
    ax.set_ylim(-0.05, 1.05)
    ax.grid(alpha=0.25)
    ax.legend(frameon=False, fontsize=9)
    fig.tight_layout()
    out = RESULT_DIR / "fig_cost_effect.png"
    fig.savefig(out)
    plt.close(fig)
    return out


def main() -> None:
    _setup_font()
    rows, raw = _load()
    outputs = [
        plot_affection(raw),
        plot_stages(raw),
        plot_metrics_table(rows),
        plot_cost_effect(rows),
    ]
    for path in outputs:
        print(f"[chart] {path}")


if __name__ == "__main__":
    main()
