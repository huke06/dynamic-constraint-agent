"""Compare paired official traces and measure observable simulator behavior."""

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median

from run import DOMAINS, write


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def trace_features(trace):
    messages = trace["messages"]
    user_turns = [m for m in messages if m["role"] == "user"]
    user_calls = [c for m in user_turns for c in (m.get("tool_calls") or [])]
    agent_turns = [m for m in messages if m["role"] == "assistant"]
    opening = next((m for m in messages if m["role"] == "user"), {})
    early_calls = 0
    for message in messages[1:]:
        if message["role"] == "assistant":
            break
        if message["role"] == "user":
            early_calls += len(message.get("tool_calls") or [])
    reference = trace["reward_info"].get("action_checks")
    return {
        "passed": abs(trace["reward_info"]["reward"] - 1) <= 1e-6,
        "termination": trace["termination_reason"], "messages": len(messages),
        "duration_seconds": trace["duration"], "first_user_calls": len(opening.get("tool_calls") or []),
        "early_user_calls": early_calls, "user_calls": len(user_calls),
        "user_tool_turns_with_text": sum(bool(m.get("tool_calls") and (m.get("content") or "").strip()) for m in user_turns),
        "user_turns_with_multiple_calls": sum(len(m.get("tool_calls") or []) > 1 for m in user_turns),
        "assistant_transfer": any(c["name"] == "transfer_to_human_agents" for m in agent_turns for c in (m.get("tool_calls") or [])),
        "missing_reference_actions": None if reference is None else sum(not c["action_match"] for c in reference),
        "failed_reward_components": [k for k, v in (trace["reward_info"].get("reward_breakdown") or {}).items() if v < 1],
    }


def summarize(rows):
    traces = [row for row in rows if row is not None]
    return {
        "scored": len(traces),
        "passed": sum(row["passed"] for row in traces),
        "termination": dict(Counter(row["termination"] for row in traces)),
        "median_messages": median(row["messages"] for row in traces),
        "median_seconds": round(median(row["duration_seconds"] for row in traces), 2),
        "median_user_calls": median(row["user_calls"] for row in traces),
        "traces_with_early_user_calls": sum(row["early_user_calls"] > 0 for row in traces),
        "traces_with_user_tool_text": sum(row["user_tool_turns_with_text"] > 0 for row in traces),
        "traces_with_multiple_user_calls_in_a_turn": sum(row["user_turns_with_multiple_calls"] > 0 for row in traces),
        "assistant_transfers": sum(row["assistant_transfer"] for row in traces),
        "passing_with_reference_actions_checked": sum(row["passed"] and row["missing_reference_actions"] is not None for row in traces),
        "passing_with_reference_actions_missing": sum(row["passed"] and bool(row["missing_reference_actions"]) for row in traces),
        "failed_reward_components": dict(Counter(c for row in traces if not row["passed"] for c in row["failed_reward_components"])),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--flash", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    errors = {(row["domain"], row["trial"], row["task_id"]): row["type"]
              for row in read(args.flash / "ERRORS.json")}
    domains = {}
    for domain in ("airline", "telecom"):
        rows = []
        for trial in range(4):
            for index in range(DOMAINS[domain]):
                name = f"{domain}-r{trial+1}-{index:03d}.json"
                base = read(args.baseline / "formal" / name)
                path = args.flash / "formal" / name
                flash = read(path) if path.is_file() else None
                key = (domain, trial, base["task_id"])
                if flash is None:
                    assert key in errors, name
                else:
                    assert (base["task_id"], base["trial"], base["seed"]) == (
                        flash["task_id"], flash["trial"], flash["seed"]
                    ), name
                rows.append({"trace": name, "task_id": base["task_id"], "trial": trial,
                             "qwen": trace_features(base), "flash": trace_features(flash) if flash else None,
                             "flash_runtime_error": errors.get(key)})
        pairs = Counter(("pass" if row["qwen"]["passed"] else "fail") + "/" +
                        ("error" if row["flash"] is None else "pass" if row["flash"]["passed"] else "fail") for row in rows)
        domains[domain] = {role: summarize([row[role] for row in rows]) for role in ("qwen", "flash")}
        domains[domain].update(pairs=dict(pairs), rows=rows)
    write(args.out, domains)


if __name__ == "__main__":
    main()
