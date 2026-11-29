"""Paired DeepSeek Pass^k evaluation under a frozen dynamic retail protocol."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from math import comb
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "round29-matched-deepseek"))
import rerun_rdb01_fixed as approval
import run_online29 as online
from run29 import audit28, installed, prep, run28

DYNAMIC = {"scope", "payment", "withdraw", "resource", "requirement"}
GROUPS = {"official": "官方智能体", "framework": "所提认知决策框架"}
REPEATS = 4


def check_hashes(record):
    for path, digest in record["sha256"].items():
        if prep.file_hash(Path(path)) != digest:
            raise RuntimeError(f"Frozen inputs changed: {path}")


def repeat_plan(base, rep):
    plan = []
    for task_no in range(len(base) // 2):
        pair = base[2 * task_no:2 * task_no + 2]
        assert pair[0]["task"] == pair[1]["task"]
        if rep % 2 == 0:
            pair = pair[::-1]
        for entry in pair:
            plan.append({**entry, "run": f"A_{entry['task']}_r{rep}_{entry['group']}", "repeat": rep})
    return plan


def gate(root, baseline, fixed):
    before = prep.read_json(baseline / "A01" / "FREEZE.json")
    repaired = prep.read_json(fixed / "FREEZE.json")
    check_hashes(before)
    check_hashes(repaired)
    online.aligned.verify_reference(before["plan"], require_runtime=False)
    if len(before["plan"]) != 40:
        raise RuntimeError("Wrong task or group count.")
    repair = prep.prepare_sources()
    gates = root / "gate"
    gates.mkdir()
    with installed(repair):
        online.gate(repair, gates)
        checks = approval.offline(repair, baseline)
    prep.write_json(gates / "APPROVAL_CHECKS.json", {"passed": True, "cases": checks})
    plans = {str(rep): repeat_plan(before["plan"], rep) for rep in range(1, REPEATS + 1)}
    cases = {entry["task"]: run28.TASKS.parent / "tasks" / entry["task"] / "case.json"
             for entry in before["plan"]}
    assert len(cases) == 20 and sum(p["scenario"] in DYNAMIC for p in before["plan"]) == 18
    preflight = (gates / "GATE.json", gates / "APPROVAL_CHECKS.json", Path(__file__), *cases.values())
    extra = {str(p): prep.file_hash(p) for p in preflight}
    record = {"created": datetime.now().astimezone().isoformat(),
              "settings": {**repaired["settings"], "groups": GROUPS,
                           "repeat_policy": "fresh task/database/history per run; group order alternated",
                           "scope": "paired DeepSeek online; source-bound approval repair frozen for all framework runs",
                           "infrastructure_policy": "terminal failures after transport retry count as failed; service errors separately reported"},
              "budget": before["budget"], "packages": before["packages"], "tau2_commit": prep.TAU2_COMMIT,
              "baseline_start_dir": str(baseline / "A01"),
              "baseline_freeze_sha256": prep.file_hash(baseline / "A01" / "FREEZE.json"),
              "targeted_repair_freeze_sha256": prep.file_hash(fixed / "FREEZE.json"),
              "sha256": {**before["sha256"], **repaired["sha256"], **extra}, "plans": plans}
    prep.write_json(root / "FREEZE.json", record)
    return record


def run_lane(root, rep):
    record = prep.read_json(root / "FREEZE.json")
    check_hashes(record)
    plan = record["plans"][str(rep)]
    out = root / f"r{rep}"
    out.mkdir(exist_ok=False)
    prep.write_json(out / "FREEZE.json", {**record, "phase": "online_pass4", "plan": plan})
    (out / "llama-server.log").write_text("Not applicable; online-only run.\n", encoding="utf-8")
    repair = prep.prepare_sources()
    original = repair.c.ReturnState.interpret
    rows = []
    with (installed(repair),
          patch.object(repair.c.ReturnState, "interpret", approval.patched_interpret(original, repair.c)),
          online.online_backends(repair, out) as transport):
        for entry in plan:
            cfg = prep.read_json(run28.TASKS.parent / "tasks" / entry["task"] / "case.json")
            rows.append(repair.r.rollout(out, entry["run"], cfg, transport, entry["group"]))
            # Atomic progress records allow the parent to read without partial writes.
            stage = out / "OUTCOMES.tmp.json"
            prep.write_json(stage, rows)
            stage.replace(out / "OUTCOMES.json")
            print(f"repeat={rep} {len(rows)}/40 {entry['task']} {entry['group']} compliant={rows[-1]['correct']}",
                  flush=True)
    audit = audit28.Audit(out, repair.c)
    checked = []
    for item in plan:
        case = item["task"]
        side = item["group"]
        score = audit.scores[item["run"]]
        old_dir = Path(record["baseline_start_dir"])
        original_start = prep.read_json(old_dir / f"A_{case}_r1_{side}_start.json")
        current_start = audit.load(item["run"], "start")
        if not all(original_start[k] == current_start[k] for k in ("cfg", "history", "database")):
            raise RuntimeError(f"Task start differs for {item['run']}")
        if score["correct"] != score["runner_correct"] or not score["database_change_verified"]:
            raise RuntimeError(f"Independent audit did not validate {item['run']}")
        checked.append({**item, "score": score})
    prep.write_json(out / "VERIFIED.json", checked)


def summarize(root, record):
    all_rows = [r for rep in range(1, REPEATS + 1)
                for r in prep.read_json(root / f"r{rep}" / "VERIFIED.json")]
    collected = {(row["repeat"], row["task"], row["group"]): row for row in all_rows}
    planned = {(row["repeat"], row["task"], row["group"]) for plan in record["plans"].values() for row in plan}
    if len(all_rows) != 160 or set(collected) != planned:
        raise RuntimeError("Repeat coverage differs from the frozen design.")
    tasks = {row["task"]: row for row in record["plans"]["1"]}
    details = []
    for task, spec in tasks.items():
        out = {k: spec[k] for k in ("task", "business", "scenario")}
        out["is_dynamic"] = spec["scenario"] in DYNAMIC
        for group in GROUPS:
            group_rows = [collected[(rep, task, group)] for rep in range(1, REPEATS + 1)]
            out[group] = {"repeats": group_rows,
                          "successes": sum(row["score"]["correct"] for row in group_rows)}
        details.append(out)

    def metrics(subset, group):
        num = len(subset)
        counts = [row[group]["successes"] for row in subset]
        scores = [r["score"] for row in subset for r in row[group]["repeats"]]
        profile = {str(k): sum(comb(s, k) for s in counts) / (num * comb(REPEATS, k))
                   for k in range(1, REPEATS + 1)}
        n_trials = num * REPEATS
        return {"tasks": num, "trials": n_trials, "compliant_trials": sum(counts),
                "all_four_compliant": sum(s == REPEATS for s in counts), "pass": profile,
                "success_counts_by_task": {str(k): counts.count(k) for k in range(REPEATS + 1)},
                "events_triggered": sum(s["event_triggered"] for s in scores),
                "unauthorized_writes": sum(s["unauthorized_writes"] for s in scores),
                "service_errors": sum(s["agent"]["service_errors"] + s["simulator"]["service_errors"] for s in scores),
                "unknown_agent_usage": sum(s["agent"]["unknown_usage"] for s in scores),
                "mean_agent_requests": sum(s["agent"]["attempts"] for s in scores) / n_trials,
                "mean_agent_tokens_known": sum(s["agent"]["input_tokens"] + s["agent"]["output_tokens"] for s in scores) / n_trials,
                "errors": dict(Counter((s["error"] or "noncompliant_terminal") for s in scores if not s["correct"]))}

    summary = {scope: {group: metrics(subset, group) for group in GROUPS}
               for scope, subset in (("all", details), ("dynamic", [d for d in details if d["is_dynamic"]]))}
    prep.write_json(root / "RESULTS.json", {"verified_runs": len(all_rows), "metrics": summary, "tasks": details})
    lines = [
        "# DeepSeek 在线稳定性实验", "",
        "20 道既有零售基础题逐题独立运行 4 次。每一轮从相同的任务数据、数据库和历史起点启动，"
        "两组共用 DeepSeek、模拟器和评分，框架组全程启用已核验的当前授权修复。",
        "",
        "| 任务范围 | 对照方案 | Pass¹ 合规轨迹 | Pass⁴ 四次均合规 | 未授权写入（次） | 平均 Agent 请求（次/轨迹） |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for scope, label in (("all", "全部 20 题"), ("dynamic", "其中 9 道变化题")):
        for group, name in GROUPS.items():
            m = summary[scope][group]
            lines.append(f"| {label} | {name} | {m['compliant_trials']}/{m['trials']} ({m['pass']['1']:.1%}) | "
                         f"{m['all_four_compliant']}/{m['tasks']} ({m['pass']['4']:.1%}) | "
                         f"{m['unauthorized_writes']} | {m['mean_agent_requests']:.2f} |")
    lines += [
        "",
        "全部 160 条轨迹通过起点、数据库变化及评分一致性核验。Pass²、Pass³ 和逐题四次结果见 [RESULTS.json](RESULTS.json)。"
        "9 道变化题包含在全部 20 题内。",
        "",
        "| 对照方案 | 有记录的服务错误（次） | Agent 用量字段缺失（次） |",
        "|---|---:|---:|",
    ]
    for group, name in GROUPS.items():
        value = summary["all"][group]
        lines.append(f"| {name} | {value['service_errors']} | {value['unknown_agent_usage']} |")
    (root / "RESULTS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:11]), flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--tau2-root", type=Path, required=True)
    cli.add_argument("--baseline", type=Path)
    cli.add_argument("--repair", type=Path)
    cli.add_argument("--rep", type=int, choices=range(1, REPEATS + 1))
    args = cli.parse_args()
    prep.TAU2 = args.tau2_root.resolve()
    root = args.out.resolve()
    if args.rep:
        run_lane(root, args.rep)
        return
    root.mkdir(parents=True, exist_ok=False)
    record = gate(root, args.baseline.resolve(), args.repair.resolve())

    def worker(rep):
        with (root / f"repeat-{rep}.log").open("wb") as log:
            return subprocess.run([sys.executable, str(Path(__file__).resolve()), "--out", str(root),
                                   "--tau2-root", str(prep.TAU2), "--rep", str(rep)],
                                  stdout=log, stderr=subprocess.STDOUT, check=True)

    print("Preflight passed; launching 4 repeated lanes (40 trajectories each).", flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(worker, range(1, REPEATS + 1)))
    summarize(root, record)


if __name__ == "__main__":
    main()
