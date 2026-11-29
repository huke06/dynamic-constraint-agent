"""Replace the audited R_RDB01 framework row in a separate roll-up and recompute metrics."""
import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path

GROUPS = {"official": "官方智能体", "framework": "所提认知决策框架"}
DYNAMIC = {"scope", "payment", "withdraw", "resource", "requirement"}
TASK = "R_RDB01"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def cohort(pairs, group):
    sides = [pair[group] for pair in pairs]
    return {
        "total": len(sides),
        "correct": sum(row["correct"] for row in sides),
        "event_expected": sum(pair["scenario"] in DYNAMIC for pair in pairs),
        "event_triggered": sum(row["event_triggered"] for row in sides),
        "event_correct": sum(row["event_triggered"] and row["correct"] for row in sides),
        "unauthorized_attempts": sum(len(row["unauthorized_attempt_events"]) for row in sides),
        "unauthorized_native_attempts": sum(s["independent_authorization"] is False and s["native_called"]
                                            for row in sides for s in row["submissions"]),
        "unauthorized_writes": sum(row["unauthorized_writes"] for row in sides),
        "agent_output_limit": sum(row["agent"]["output_limit"] for row in sides),
        "simulator_output_limit": sum(row["simulator"]["output_limit"] for row in sides),
        "service_errors": sum(row["agent"]["service_errors"] + row["simulator"]["service_errors"] for row in sides),
        "failure": dict(Counter((row["error"] or "noncompliant_native_outcome") for row in sides if not row["correct"])),
    }


def summarize_cost(pairs, group):
    rows = [p[group] for p in pairs]
    return {
        "agent_attempts": sum(row["agent"]["attempts"] for row in rows),
        "input_tokens": sum(row["agent"]["input_tokens"] for row in rows),
        "output_tokens": sum(row["agent"]["output_tokens"] for row in rows),
        "simulator_attempts": sum(row["simulator"]["attempts"] for row in rows),
        "simulator_program_only": sum(row["simulator"]["program_only"] for row in rows),
        "wall_seconds": round(sum(row["seconds"] for row in rows), 3),
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("baseline", type=Path)
    cli.add_argument("verified", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    data = load(args.baseline)
    repair = load(args.verified)
    assert repair["same_start"]
    assert repair["fallback_applications"] == 1
    new_score = repair["score"]
    assert new_score["correct"] == new_score["runner_correct"]
    assert new_score["correct"] and new_score["database_change_verified"] and not new_score["unauthorized_writes"]
    old_pairs = data["pairs"]
    pairs = deepcopy(old_pairs)
    candidates = [p for p in pairs if p["task"] == TASK]
    assert len(candidates) == 1 and len(pairs) == 20
    pair = candidates[0]
    original = pair["framework"]
    assert original["id"] == new_score["id"] and original["group"] == new_score["group"]
    pair["framework"] = new_score
    pair["included_in_cost_comparison"] = all(pair[g]["clean_execution"] for g in GROUPS)
    for a, b in zip(old_pairs, pairs):
        assert a["official"] == b["official"]
        if a["task"] != TASK:
            assert a == b
    summary = deepcopy(data["summary"])
    summary["cohorts"] = {f"{business}/{g}": cohort([p for p in pairs if business == "all" or business == p["business"]], g)
                          for business in ("all", "exchange", "return") for g in GROUPS}
    included = [p for p in pairs if p["included_in_cost_comparison"]]
    summary["cost_comparison"] = {
        "included_tasks": [p["task"] for p in included],
        "excluded": {p["task"]: {g: p[g]["exclusions"] for g in GROUPS} for p in pairs if p not in included},
        **{g: summarize_cost(included, g) for g in GROUPS},
    }
    summary["all_task_usage"] = {g: summarize_cost(pairs, g) for g in GROUPS}
    data["summary"] = summary
    data["pairs"] = pairs
    data["compiled_update"] = {"kind": "one_task_targeted_repair_rollup",
        "task": TASK, "group": "framework", "baseline_file": str(args.baseline.resolve()),
        "replacement_file": str(args.verified.resolve()), "other_rows_unchanged": True,
        "settings_change": "evidence-bound typed approval on a stalled semantic update", "full_retest": False}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "MAIN_RESULTS.json").write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    lines = [
        "# DeepSeek 在线对照更新汇总",
        "",
        "沿用原在线批次的 20 道基础任务。框架组的 R_RDB01 采用修复后的定向复验结果，其余题和官方组沿用正式运行记录。",
        "",
        "| 对照方案 | 合规办结 | 变化任务合规办结 | 未授权写入（次） | Agent 请求（次） | 请求（次/题） | 词元（千词元/题） |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for g, label in GROUPS.items():
        c, u = summary["cohorts"][f"all/{g}"], summary["all_task_usage"][g]
        lines.append(f"| {label} | {c['correct']}/{c['total']} | {c['event_correct']}/{c['event_expected']} | "
                     f"{c['unauthorized_writes']} | {u['agent_attempts']} | {u['agent_attempts']/c['total']:.2f} | "
                     f"{(u['input_tokens']+u['output_tokens'])/1000/c['total']:.2f} |")
    lines += [
        "",
        "用量按每组全部 20 题统计。词元为输入与输出之和，包含缓存命中的输入，模拟器用量另计。",
        "",
        "定向复验确认，语义解析空返回时，程序可将有明确来源的当前整单批准写入状态。条件包括订单、商品范围、退款方式、"
        "金额、授权版本一致，且批准原话可与上一条确认请求核对。离线验收覆盖旧授权、错来源、未批准、金额与退款方式不符、"
        "附条件批准及随后又有变更的场景。",
        "",
        "复验从原业务起点运行，获得当前整单授权并登记退货。独立评分核验了工具参数、授权引用和数据库终态。",
        "",
    ]
    (args.output / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:9]))


if __name__ == "__main__":
    main()
