"""Run DeepSeek through the frozen Round 28 framework, evaluator and local simulator."""

import argparse
from contextlib import contextmanager
from datetime import datetime
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from zipfile import ZipFile

ROUND = Path(__file__).resolve().parent
REFERENCE = ROUND.parent / "round28-local-4b"
sys.path.insert(0, str(REFERENCE))

import audit28
import run28
from runtime28 import backends, installed, prep

AGENT_MODEL = "deepseek-flash"
ASSETS = (prep.GGUF, prep.SERVER, prep.SERVER.with_name("ggml-cuda.dll"))


def reference_freeze():
    with ZipFile(REFERENCE / "artifacts" / "A01.zip") as archive:
        return json.loads(archive.read("A01/FREEZE.json"))


def reference_digest(path, freeze):
    if path.is_relative_to(prep.REPO):
        relative = path.relative_to(prep.REPO).as_posix()
    else:
        relative = path.relative_to(prep.WORKSPACE).as_posix()
    matches = [digest for name, digest in freeze["sha256"].items()
               if name.replace("\\", "/").endswith("/" + relative)]
    if len(matches) != 1:
        raise RuntimeError(f"Cannot resolve a unique Round 28 hash for {relative}")
    return matches[0]

def verify_reference(plan, require_runtime):
    freeze = reference_freeze()
    assert plan == freeze["plan"], "The registered task order differs from Round 28."
    assert len(plan) == 40 and len({entry["task"] for entry in plan}) == 20
    budget = prep.read_json(prep.ROUND26 / "configs" / "MODEL_BUDGET.json")
    assert {k: v for k, v in budget.items() if k != "model"} == freeze["budget"]
    source_files = (
        REFERENCE / "run28.py", REFERENCE / "runtime28.py", REFERENCE / "CONFIG.json",
        run28.TASKS, prep.ROUND26 / "configs" / "FREEZE.json",
        prep.ROUND26 / "versions" / "statefix3" / "FREEZE.json",
        *(run28.PREVIOUS / name for name in
          ("run27.py", "prepare27.py", "simulator27.py", "recheck27.py", "recheck_amount27.py")),
    )
    bad = [p.name for p in source_files if prep.file_hash(p) != reference_digest(p, freeze)]
    if bad:
        raise RuntimeError("Round 28 source hashes differ: " + ", ".join(bad))
    if require_runtime:
        missing = [str(p) for p in ASSETS if not p.is_file()]
        if missing:
            raise RuntimeError("Round 28 simulator assets are missing: " + ", ".join(missing))
        bad = [p.name for p in ASSETS if prep.file_hash(p) != reference_digest(p, freeze)]
        if bad:
            raise RuntimeError("Round 28 simulator hashes differ: " + ", ".join(bad))
        packages = {name: importlib.metadata.version(name) for name in freeze["packages"]}
        if packages != freeze["packages"]:
            raise RuntimeError(f"Round 28 Python package versions differ: {packages}")


@contextmanager
def cloud_transport(repair, out):
    """Use the archived API transport for Agent calls and unchanged Round 28 local simulation."""
    from tau2.utils import llm_utils

    baseline = repair.c.a2.b
    with patch.object(baseline, "MODEL", AGENT_MODEL):
        with prep.server(out), backends.simulator(repair, out) as simulator:
            transport = repair.c.Transport(out)
            agent_json = transport.json

            def routed(messages, role, trigger, max_tokens=1700):
                if role == "simulator":
                    return simulator.extract(messages, transport.branch, trigger, max_tokens)
                return agent_json(messages, role, trigger, max_tokens)

            try:
                transport.json = routed
                with (patch.object(llm_utils, "completion", transport.official_completion),
                      patch.object(llm_utils, "get_response_cost", lambda _: None)):
                    yield transport
            finally:
                transport.close()


def gate(repair, out):
    prep.offline_checks(repair, out)
    generic = run28.generic_replays(repair.c)
    negatives = run28.negative_fixtures(repair, out)
    probe_dir = out / "api_probe"
    probe_dir.mkdir()
    with cloud_transport(repair, probe_dir) as transport:
        with patch.object(prep, "MODEL", AGENT_MODEL):
            native = prep.native_tool_probe(repair, transport)
    if not all(native.values()):
        raise RuntimeError(f"Native tool round-trip failed: {native}")
    report = {"passed": True, "generic_replays": generic, "authorization_replays": negatives,
              "deepseek_native_tool_probe": native}
    prep.write_json(out / "GATE.json", report)
    return report


def freeze(out, phase, plan, extra=()):
    run28_freeze(out, phase, plan, (*extra, Path(__file__), REFERENCE / "audit28.py"))
    path = out / "FREEZE.json"
    record = prep.read_json(path)
    record["settings"].update({
        "agent_model": AGENT_MODEL,
        "official_agent": "unchanged native LLMAgent and native tools; DeepSeek completion transport",
        "reference_batch": "Round 28 A01",
        "designed_change": "Agent backend only; the simulator uses the frozen local Qwen3.5-4B",
    })
    record["reference_commit"] = "f6c1aa0"
    record["recorded_at"] = datetime.now().astimezone().isoformat()
    prep.write_json(path, record)


run28_freeze = run28.freeze


def compare(audit, summary, output):
    local = prep.read_json(REFERENCE / "MAIN_RESULTS.json")
    cloud = prep.read_json(audit.out / "PAIRS.json")
    cfg = local["freeze"]
    assert cfg["budget"] == audit.freeze["budget"]
    assert cfg["tau2_commit"] == audit.freeze["tau2_commit"]
    assert summary["independent_scores_match"] and local["summary"]["independent_scores_match"]
    assert len(cloud) == len(local["pairs"]) == 20
    groups = ("official", "framework")
    costs = {"task_ids": []}
    detailed = []
    with ZipFile(REFERENCE / "artifacts" / "A01.zip") as archive:
        for api, four_b in zip(cloud, local["pairs"]):
            name = api["task"]
            assert name == four_b["task"]
            out = {"task": name, "business": api["business"], "scenario": api["scenario"]}
            for side in groups:
                file = four_b[side]["id"] + "_start.json"
                api_start = audit.load(api[side]["id"], "start")
                local_start = json.loads(archive.read("A01/" + file))
                assert all(api_start[k] == local_start[k] for k in ("cfg", "history", "database")), name
            both = bool(api["included_in_cost_comparison"] and four_b["included_in_cost_comparison"])
            if both:
                costs["task_ids"].append(name)
            out["common_cost_pair"] = both
            for env, record in (("DeepSeek API", api), ("本地 Qwen3.5-4B", four_b)):
                out[env] = {side: {
                    key: record[side][key] for key in
                    ("correct", "event_triggered", "unauthorized_writes", "unauthorized_attempt_events",
                     "agent", "simulator", "exclusions", "error", "source")
                } for side in groups}
            detailed.append(out)
    models = {}
    for env, data in (("DeepSeek API", summary), ("本地 Qwen3.5-4B", local["summary"])):
        models[env] = {side: {
            **data["cohorts"]["all/" + side],
            "common_cost": {k: sum(row[env][side]["agent"][k] for row in detailed if row["common_cost_pair"])
                            for k in ("attempts", "input_tokens", "output_tokens")},
        } for side in groups}
    prep.write_json(output, {"status": "complete", "base_tasks": len(detailed),
                            "models": models, "common_cost": costs, "pairs": detailed})
    return models, costs


def write_report(out, models, costs):
    lines = [
        "# 第 29 轮 同一配置下的 DeepSeek 复跑",
        "",
        "复用第 28 轮的任务、框架、共享本地模拟器和评分。每组各完成 20 道同起点任务。"
        "下表的合规数按工具参数、当前整单授权和数据库终态逐题独立复算。",
        "",
        "| Agent 后端 | 方案 | 合规题数 | 变化后合规 | 无有效授权写入 |",
        "|---|---|---:|---:|---:|",
    ]
    for env, by_group in models.items():
        for side, label in (("official", "官方智能体"), ("framework", "所提认知决策框架")):
            v = by_group[side]
            lines.append(f"| {env} | {label} | {v['correct']}/{v['total']} | "
                         f"{v['event_correct']}/{v['event_expected']} | {v['unauthorized_writes']} |")
    n = len(costs["task_ids"])
    lines += [
        "", f"模型投入按四种配置均合规、用量完整且通过相同过程质量筛查的 {n} 道共同题汇总。",
        "输入词元为各模型服务报告的累计量，包含缓存命中的输入。不同后端的分词器各自计数。",
        "", "| Agent 后端 | 方案 | Agent 请求（次） | 累计输入（词元） |",
        "|---|---|---:|---:|",
    ] if n else ["", "四种配置均通过投入比较条件的共有题数为 0，投入比较留空。"]
    if n:
        for env, by_group in models.items():
            for side, label in (("official", "官方智能体"), ("framework", "所提认知决策框架")):
                v = by_group[side]["common_cost"]
                lines.append(f"| {env} | {label} | {v['attempts']} | {v['input_tokens']:,} |")
    lines += ["", "逐题排除原因、错误和轨迹摘要见 [MATCHED.json](MATCHED.json)。"
                   "冻结配置、原始运行轨迹和独立复算位于同一批次目录。", ""]
    (out / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("check", "run"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tau2-root", type=Path)
    args = parser.parse_args()
    if args.tau2_root:
        prep.TAU2 = args.tau2_root.resolve()
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    plan = prep.formal_plan(prep.read_json(run28.TASKS), [])["main"]
    verify_reference(plan, require_runtime=args.phase == "run")
    if args.phase == "run" and not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError("DEEPSEEK_API_KEY is missing.")
    repair = prep.prepare_sources()
    with installed(repair):
        if args.phase == "check":
            prep.offline_checks(repair, root)
            generic = run28.generic_replays(repair.c)
            prep.write_json(root / "CHECK.json", {"verified_reference_plan": len(plan), 
                "source_hashes_match_round28": True, "generic_replays": generic,
                "runtime_assets_present": {p.name: p.is_file() for p in ASSETS}})
            return
        preflight = root / "gate"
        preflight.mkdir()
        gate(repair, preflight)
        formal = root / "A01"
        formal.mkdir()
        with patch.object(backends, "backends", cloud_transport), patch.object(run28, "freeze", freeze):
            run28.main_runs(repair, formal, preflight)
    audit = audit28.Audit(formal, repair.c)
    summary = audit28.main_summary(audit)
    audit28.export_main(audit, summary, root / "MAIN_RESULTS.json")
    models, costs = compare(audit, summary, root / "MATCHED.json")
    write_report(root, models, costs)


if __name__ == "__main__":
    main()
