"""Draw reviewer-facing paired dot plots from audited data."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties, fontManager
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator

GROUPS = ("official", "framework")
INK = "#233641"
GRID = "#D8DDE0"
MODEL_ORDER = ("DeepSeek API", "本地 Qwen3.5-4B")


def draw(series, n, output, font, preview=False):
    fontManager.addfont(font)
    plt.rcParams.update({
        "font.family": ["DejaVu Sans", FontProperties(fname=font).get_name()],
        "pdf.fonttype": 42, "axes.unicode_minus": False, "text.color": INK,
        "axes.labelcolor": INK, "xtick.color": INK, "ytick.color": INK,
    })
    options = [
        ("合规办结", "合规题数（道）", lambda item: (item["correct"], f"{item['correct']}/{item['total']}"), 20),
        ("模型请求", "请求次数（次）", lambda item: (item["common_cost"]["attempts"], str(item["common_cost"]["attempts"])), None),
        ("输入词元", "累计输入（万词元）",
            lambda item: (item["common_cost"]["input_tokens"] / 10000, f"{item['common_cost']['input_tokens']/10000:.2f}"), None),
    ]
    if not n:
        options = options[:1]
    fig, axes = plt.subplots(1, len(options), squeeze=False, figsize=(6.65, 2.38 if not preview else 1.95))
    fig.subplots_adjust(left=0.175, right=0.962, bottom=0.27, top=0.76, wspace=0.40)
    handles = [
        Line2D([], [], marker="o", linestyle="none", markerfacecolor="white", markeredgecolor=INK,
               markeredgewidth=1.05, markersize=5.8, label="官方智能体"),
        Line2D([], [], marker="s", linestyle="none", markerfacecolor=INK, markeredgecolor=INK,
               markersize=5.1, label="所提认知决策框架"),
    ]
    fig.legend(handles=handles, ncols=2, frameon=False, loc="upper center", bbox_to_anchor=(0.565, 1.0),
               handletextpad=0.40, columnspacing=1.35, fontsize=9)
    for idx, (title, label, points, limit) in enumerate(options):
        ax = axes[0, idx]
        measures = [[points(outcome[side]) for side in GROUPS] for outcome in series.values()]
        upper = limit or max(1, max(v for row in measures for v, _ in row))
        for y, ((left, ltxt), (right, rtxt)) in enumerate(measures):
            spread = 0.035 if abs(left - right) / upper < 0.03 else 0.0
            ax.plot([left, right], [y - spread, y + spread], color="#98A1A7", lw=0.9, zorder=3)
            ax.plot(left, y - spread, marker="o", markerfacecolor="white", markeredgecolor=INK,
                    markeredgewidth=1.05, markersize=5.6, linestyle="none", zorder=4)
            ax.plot(right, y + spread, marker="s", markerfacecolor=INK, markeredgecolor=INK,
                    markersize=4.9, linestyle="none", zorder=4)
            for x, y_pos, text, shift, va in ((left, y - spread, ltxt, 7, "bottom"),
                                                (right, y + spread, rtxt, -7, "top")):
                ax.annotate(text, (x, y_pos), xytext=(0, shift), textcoords="offset points",
                            ha="center", va=va, fontsize=8.3)
        ax.set(xlim=(-upper * 0.045, upper * 1.14), ylim=(len(series)-0.54, -0.47))
        ax.set_yticks(range(len(series)), list(series) if idx == 0 else [""] * len(series), fontsize=8.4)
        ax.set_title(f"{chr(97+idx)}  {title}" + (f"（n={n}）" if idx > 0 else ""),
                     loc="left", pad=6.5, fontsize=9.6)
        ax.set_xlabel(label, fontsize=8.6)
        if limit:
            ax.set_xticks((0, 5, 10, 15, 20))
        else:
            ax.xaxis.set_major_locator(MaxNLocator(nbins=4, integer=(idx == 1), prune="upper"))
        ax.tick_params(axis="y", length=0, pad=6)
        ax.tick_params(axis="x", labelsize=8.0, length=2.4, width=0.6)
        ax.set_axisbelow(True)
        ax.xaxis.grid(color=GRID, linewidth=0.55)
        for name, spine in ax.spines.items():
            spine.set_visible(name == "bottom")
            spine.set_color(INK)
            spine.set_linewidth(0.62)
    for suffix in ("png", "pdf"):
        fig.savefig(output.with_suffix("." + suffix), dpi=600, facecolor="white")
    plt.close(fig)


def read_series(path, preview):
    result = json.loads(path.read_text(encoding="utf-8"))
    if not preview:
        if result.get("status") != "complete" or result.get("base_tasks") != 20:
            raise ValueError("Use the complete matched report from run29.py.")
        return {name: result["models"][name] for name in MODEL_ORDER}, len(result["common_cost"]["task_ids"])
    summary = result["summary"]
    costs = summary["cost_comparison"]
    local = {
        name: {**summary["cohorts"]["all/" + name],
               "common_cost": {"attempts": costs[name]["agent_attempts"],
                               "input_tokens": costs[name]["input_tokens"]}}
        for name in GROUPS
    }
    return {"本地 Qwen3.5-4B": local}, len(costs["included_tasks"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--font", default=Path("C:/Windows/Fonts/simhei.ttf"), type=Path)
    parser.add_argument("--local-preview", action="store_true", help="Draw Round 28 local only as a layout preview.")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    draw(*read_series(args.input, args.local_preview), args.output, args.font, args.local_preview)


if __name__ == "__main__":
    main()
