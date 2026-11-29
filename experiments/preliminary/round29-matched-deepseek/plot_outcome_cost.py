"""Plot verified DeepSeek completion rate against Agent tokens per registered task."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties, fontManager
from matplotlib.ticker import MaxNLocator

INK = "#242729"
GRID = "#DBDEDF"
METHODS = (
    ("official", "官方智能体", "o", "white"),
    ("framework", "所提认知决策框架", "s", INK),
)


def usage_by_group(path, rows):
    usage = {group: dict(attempts=0, input_tokens=0, output_tokens=0, cache_hit=0, cache_miss=0)
             for group, *_ in METHODS}
    for line in path.read_text(encoding="utf-8").splitlines():
        request = json.loads(line)
        stats = usage[request["branch"].rsplit("_", 1)[-1]]
        row = request.get("usage")
        if not row:
            raise ValueError("A request lacks provider usage; verify the cost accounting first.")
        stats["attempts"] += 1
        stats["input_tokens"] += row["prompt_tokens"]
        stats["output_tokens"] += row["completion_tokens"]
        stats["cache_hit"] += row["prompt_cache_hit_tokens"]
        stats["cache_miss"] += row["prompt_cache_miss_tokens"]
    for (group, *_), outcome in zip(METHODS, rows):
        stats = usage[group]
        assert stats["attempts"] == outcome["all_agent_requests"]
        assert stats["cache_hit"] + stats["cache_miss"] == stats["input_tokens"]
        stats["tokens_per_task"] = (stats["input_tokens"] + stats["output_tokens"]) / outcome["n"]
    return usage

def plot(source, output, font):
    record = json.loads(source.read_text(encoding="utf-8"))
    if record.get("status") != "complete" or record.get("environment") != "DeepSeek API":
        raise ValueError("待在线批次结束并复核后出图。")
    rows = [record["groups"][key] for key, *_ in METHODS]
    if [row["n"] for row in rows] != [20, 20]:
        raise ValueError("期望两组各有 20 道已审核的基础题。")
    if any(row["service_errors"] for row in rows):
        raise ValueError("存在服务错误，请先确认正式批次归因。")

    usage = usage_by_group(source.parent / "A01" / "model_calls.jsonl", rows)
    values = [usage[group]["tokens_per_task"] / 1000 for group, *_ in METHODS]
    (source.parent / "COST_ACCOUNTING.json").write_text(
        json.dumps(usage, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    fontManager.addfont(font)
    plt.rcParams.update({
        "font.family": ["DejaVu Sans", FontProperties(fname=font).get_name()],
        "font.size": 9, "pdf.fonttype": 42, "text.color": INK, "axes.labelcolor": INK,
        "xtick.color": INK, "ytick.color": INK,
    })
    fig, ax = plt.subplots(figsize=(4.75, 3.2), facecolor="white")
    fig.subplots_adjust(left=0.17, right=0.95, top=0.80, bottom=0.21)
    xmax = max(values) * 1.30
    lifts = (10, -16)
    threshold = 0.22 * xmax
    near = (abs(values[0] - values[1]) < threshold and
            abs(rows[0]["correct"] - rows[1]["correct"]) <= 2)
    for i, ((_, label, shape, fill), row) in enumerate(zip(METHODS, rows)):
        x = values[i]
        y = 100 * row["correct"] / row["n"]
        ax.plot(x, y, marker=shape, markeredgecolor=INK, markerfacecolor=fill, markersize=6.0 + i,
                markeredgewidth=1.05, linestyle="none", label=label, clip_on=False, zorder=4-i)
        align = "right" if x > xmax * 0.62 else "left"
        dx = -7 if align == "right" else 7
        dy = lifts[i] if near else 5
        if y > 96 and dy > 0:
            dy = -12 if not near else (1 if i == 0 else -18)
        ax.annotate(f"{row['correct']}/{row['n']} 题  ·  {x:.2f} 千词元/题", (x, y), xytext=(dx, dy),
                    textcoords="offset points", va="center", ha=align, fontsize=8.4, zorder=5)

    lowest = min(100 * row["correct"] / row["n"] for row in rows)
    focus = lowest >= 70
    bottom = int(lowest // 5) * 5 - 10 if focus else 0
    step = 5 if focus else 20
    ax.set(xlim=(0, max(xmax, 1)), ylim=(bottom, 106), yticks=range(bottom, 101, step))
    ax.xaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 2.5, 5, 10], prune="upper"))
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    for spine in ("bottom", "left"):
        ax.spines[spine].set_linewidth(0.7)
        ax.spines[spine].set_color(INK)
    ax.set_axisbelow(True)
    ax.yaxis.grid(True, color=GRID, lw=0.55)
    ax.set_xlabel("每题平均 Agent 词元（千词元）", labelpad=8)
    ax.set_ylabel("合规办结率（%）", labelpad=8)
    ax.tick_params(length=3.0, width=0.7)
    ax.legend(ncols=2, frameon=False, loc="lower left", bbox_to_anchor=(-0.01, 1.08),
              borderaxespad=0, columnspacing=1.25, handletextpad=0.38, fontsize=8.8)
    output.parent.mkdir(parents=True, exist_ok=True)
    for extension in ("png", "pdf"):
        fig.savefig(output.with_suffix("." + extension), dpi=600, facecolor="white")
    plt.close(fig)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("report", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--font", type=Path, default=Path("C:/Windows/Fonts/simhei.ttf"))
    args = cli.parse_args()
    plot(args.report, args.output, args.font)


if __name__ == "__main__":
    main()
