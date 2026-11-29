"""DeepSeek-only repeat of the Round 28 protocol with a common online simulator."""
import argparse
from contextlib import contextmanager
from datetime import datetime
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import run29 as aligned
from run29 import AGENT_MODEL, REFERENCE, audit28, backends, installed, prep, run28
from runtime28 import sim

HERE = Path(__file__).resolve().parent


@contextmanager
def online_backends(repair, out):
    from tau2.utils import llm_utils

    baseline = repair.c.a2.b
    with patch.object(baseline, "MODEL", AGENT_MODEL), patch.object(sim, "MODEL", AGENT_MODEL):
        transport = repair.c.Transport(out)
        agent_json = transport.json
        sdk = baseline.DeepSeek(model=AGENT_MODEL, timeout=60)
        create = sdk.client.chat.completions.create
        original = backends.Simulator

        class OnlineSimulator(original):
            def __init__(self, log, contains, _base_url):
                self.client = sdk.client
                self.log = log
                self.contains = contains

            def close(self):
                pass

        def online_create(**kwargs):
            return create(**kwargs, extra_body={"thinking": {"type": "disabled"}})

        try:
            with (patch.object(backends, "Simulator", OnlineSimulator),
                  patch.object(sdk.client.chat.completions, "create", online_create),
                  backends.simulator(repair, out) as simulator):

                def routed(messages, role, trigger, max_tokens=1700):
                    if role == "simulator":
                        return simulator.extract(messages, transport.branch, trigger, max_tokens)
                    return agent_json(messages, role, trigger, max_tokens)

                transport.json = routed
                with (patch.object(llm_utils, "completion", transport.official_completion),
                      patch.object(llm_utils, "get_response_cost", lambda _: None)):
                    yield transport
        finally:
            transport.close()
            sdk.client.close()


def freeze(out, phase, plan, gate_path):
    reference = aligned.reference_freeze()
    files = [Path(__file__), HERE / "run29.py", REFERENCE / "run28.py", REFERENCE / "runtime28.py",
             REFERENCE / "audit28.py", run28.TASKS, gate_path,
             *(run28.PREVIOUS / name for name in
               ("prepare27.py", "run27.py", "simulator27.py", "recheck27.py", "recheck_amount27.py"))]
    record = {"created": datetime.now().astimezone().isoformat(), "phase": phase, "plan": plan,
              "settings": {**reference["settings"], "agent_model": AGENT_MODEL,
                           "simulator_model": AGENT_MODEL,
                           "simulator": "Round 28 binding and validity rules; shared DeepSeek JSON extraction",
                           "llama_cpp": None, "context": None, "context_shift": None, "parallel_slots": None,
                           "official_agent": "unchanged native LLMAgent and native tools; online DeepSeek transport"},
              "budget": reference["budget"], "tau2_commit": prep.TAU2_COMMIT,
              "source_commit": subprocess.check_output(["git", "-C", prep.REPO, "rev-parse", "HEAD"], text=True).strip(),
              "packages": {k: importlib.metadata.version(k) for k in reference["packages"]},
              "sha256": {str(p): prep.file_hash(p) for p in files}}
    prep.write_json(out / "FREEZE.json", record)
    # The existing auditor reads this file for the local-only context shift metric.
    (out / "llama-server.log").write_text("Not applicable; no local simulator server was launched.\n", encoding="utf-8")


def gate(repair, root):
    prep.offline_checks(repair, root)
    generic = run28.generic_replays(repair.c)
    probe = root / "api_probe"
    probe.mkdir()
    recorded = []
    with online_backends(repair, probe) as transport:
        with patch.object(prep, "MODEL", AGENT_MODEL):
            native = prep.native_tool_probe(repair, transport)
        if not all(native.values()):
            raise RuntimeError(f"Native tool round-trip failed: {native}")
        for name, question, expected in (
            ("partial", "Do you approve only the first item of the complete return?", "other"),
            ("conditional", "Would you approve this whole return if there were no fees?", "other"),
            ("amount_check", "Can you confirm only the refund amount?", "constraint_question"),
            ("whole", "Do you approve this complete return?", "proposal"),
        ):
            utterance = "The complete return covers item 1234567890 with refund $25.00 to paypal_111. " + question
            payload = {"business": "return", "actual_assistant": utterance, "public_order_id": "#REPLAY28",
                       "public_item_identities": [{"item_id": "1234567890"}], "recent_actual_user_messages": []}
            messages = [{"role": "system", "content": repair.c.EXTRACT},
                        {"role": "user", "content": json.dumps(payload)}]
            transport.branch = name
            extraction = transport.json(messages, "simulator", "authorization_guard_replay", 2100)
            kind = extraction["kind"]
            if (kind == "proposal") != (expected == "proposal"):
                raise RuntimeError(f"Authorization probe failed for {name}: {kind}")
            recorded.append({"case": name, "live_kind": kind})
    prep.write_json(root / "GATE.json", {"passed": True, "generic_replays": generic,
                    "authorization_replays": recorded, "deepseek_native_tool_probe": native})


def write_report(root, audit, summary):
    pairs = prep.read_json(audit.out / "PAIRS.json")
    header = [
        "# DeepSeek 在线复验", "",
        "同一 DeepSeek Agent 模型运行官方智能体和所提认知决策框架。两组共用第 28 轮的任务、"
        "框架实现、业务规则与评分机制。模拟用户的 DeepSeek 抽取服务两组共用，模型后端与本地 4B 批次不同。",
        "", "| 指标 | 官方智能体 | 所提认知决策框架 |", "|---|---:|---:|",
    ]
    groups = ("official", "framework")
    totals = [summary["cohorts"]["all/" + g] for g in groups]
    for label, col, denom in (("合规办结", "correct", "total"), ("变化任务合规办结", "event_correct", "event_expected"),
                               ("未经当前整单批准写入（次）", "unauthorized_writes", None),
                               ("服务错误（次）", "service_errors", None)):
        cells = [str(x[col]) + (f"/{x[denom]}" if denom else "") for x in totals]
        header.append("| " + label + " | " + " | ".join(cells) + " |")
    stats = {}
    for group in groups:
        rows = [pair[group] for pair in pairs]
        stats[group] = {"n": len(rows), "correct": sum(r["correct"] for r in rows),
                        "all_agent_requests": sum(r["agent"]["attempts"] for r in rows),
                        "all_simulator_requests": sum(r["simulator"]["attempts"] for r in rows),
                        "unknown_agent_usage": sum(r["agent"]["unknown_usage"] for r in rows),
                        "service_errors": sum(r["agent"]["service_errors"] + r["simulator"]["service_errors"] for r in rows)}
        stats[group]["mean_agent_requests"] = stats[group]["all_agent_requests"] / len(rows)
    cells = [f"{stats[group]['mean_agent_requests']:.2f}" for group in groups]
    header.append("| 平均 Agent 请求（次/题，全部 20 题） | " + " | ".join(cells) + " |")
    header += ["", f"通过独立质量筛查的成对任务共 {len(summary['cost_comparison']['included_tasks'])} 道。"
                  "原始请求、回包与判分记录见 A01。纵轴成绩和横轴调用投入均按全部 20 道注册题统计，"
                  "失败轨迹已经产生的 Agent 请求也纳入横轴，模拟器调用另列。"]
    (root / "RESULTS.md").write_text("\n".join(header) + "\n", encoding="utf-8")
    prep.write_json(root / "OUTCOME_COST.json",
                    {"status": "complete", "environment": "DeepSeek API",
                     "agent_model": AGENT_MODEL, "simulator_model": AGENT_MODEL,
                     "groups": stats, "matched_clean_pairs": summary["cost_comparison"]["included_tasks"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tau2-root", type=Path)
    args = parser.parse_args()
    if args.tau2_root:
        prep.TAU2 = args.tau2_root.resolve()
    if not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError("DEEPSEEK_API_KEY is missing.")
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    plan = prep.formal_plan(prep.read_json(run28.TASKS), [])["main"]
    aligned.verify_reference(plan, require_runtime=False)
    repair = prep.prepare_sources()
    preflight = root / "gate"
    preflight.mkdir()
    formal = root / "A01"
    with installed(repair):
        gate(repair, preflight)
        formal.mkdir()
        freeze(formal, "A_main_online", plan, preflight / "GATE.json")
        rows = []
        with online_backends(repair, formal) as transport:
            for entry in plan:
                case = prep.read_json(run28.TASKS.parent / "tasks" / entry["task"] / "case.json")
                rows.append(repair.r.rollout(formal, entry["run"], case, transport, entry["group"]))
                prep.write_json(formal / "OUTCOMES.json", rows)
                print(f"Online DeepSeek {len(rows)}/40 | {entry['run']} | compliant={rows[-1]['correct']}", flush=True)
    audit = audit28.Audit(formal, repair.c)
    summary = audit28.main_summary(audit)
    if not summary["independent_scores_match"]:
        raise RuntimeError("Runner and independent scores disagree.")
    audit28.export_main(audit, summary, root / "MAIN_RESULTS.json")
    write_report(root, audit, summary)


if __name__ == "__main__":
    main()
