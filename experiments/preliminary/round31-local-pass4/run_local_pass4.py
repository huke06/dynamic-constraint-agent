"""Repeat the registered 20 retail tasks under the Round 28 local runtime."""
import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime
from math import comb
from pathlib import Path
import sys
from unittest.mock import patch
from zipfile import ZipFile
import json

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "round30-pass4"))
import run_pass4 as previous
from run_pass4 import GROUPS, DYNAMIC, REPEATS, approval, audit28, installed, online, prep, run28

ARCHIVE = online.REFERENCE / "artifacts" / "A01.zip"


def baseline(archive, run, kind):
    return json.loads(archive.read(f"A01/{run}_{kind}.json"))


def approval_gate(repair, archive):
    trace = baseline(archive, approval.BRANCH, "trace")
    snapshots = (event["before"] for event in trace if event["module"] == "semantic_update")
    saved = None
    # Round 28 successfully ingested the latest approved proposal. Reuse its state before ingestion.
    for snap in snapshots:
        if len(snap["pending"]) == 1 and snap["asks"].get(str(snap["pending"][0]), {}).get("approved") is True:
            saved = snap
    if saved is None:
        raise RuntimeError("No typed current approval in the archived Round 28 trajectory.")
    fields = ("history", "pending", "asks", "observed", "plan", "scope", "payment",
              "withdrawn", "authorization", "parsed_history")

    def reconstructed():
        w = repair.r.snapshot(saved["cfg"], None, "framework")
        for key in fields:
            setattr(w, key, deepcopy(saved[key]))
        w.env_epoch = saved["environment_only"]["epoch"]
        return w

    world = reconstructed()
    assert approval.bind_current_approval(repair.c, world, []) and world.current_auth()
    world = reconstructed()
    world.asks[str(world.pending[0])]["epoch"] -= 1
    assert not approval.bind_current_approval(repair.c, world, []) and not world.current_auth()
    world = reconstructed()
    world.history[-1]["content"] += " Only if there are no fees."
    assert not approval.bind_current_approval(repair.c, world, []) and not world.current_auth()
    return {"typed_approval": True, "stale_epoch_rejected": True, "conditional_approval_rejected": True}


def configure(args, root):
    frozen = online.aligned.reference_freeze()
    online.aligned.verify_reference(frozen["plan"], require_runtime=False)
    prep.TAU2 = args.tau2_root.resolve()
    prep.GGUF = args.gguf.resolve()
    prep.SERVER = args.server.resolve()
    prep.PORT = args.port
    prep.BASE_URL = f"http://127.0.0.1:{prep.PORT}/v1"
    repair = prep.prepare_sources()
    gates = root / "gate"
    gates.mkdir()
    with ZipFile(ARCHIVE) as archive, installed(repair):
        prep.offline_checks(repair, gates)
        generic = run28.generic_replays(repair.c)
        auth = approval_gate(repair, archive)

    if args.check_only:
        prep.write_json(gates / "LOCAL_PREFLIGHT.json", {"mode": "check_only", "generic": generic, "approval": auth})
        print("Archived task plan, source checks, and authorization regressions passed.")
        return None, None

    assets = [prep.GGUF, prep.SERVER, prep.SERVER.with_name("ggml-cuda.dll")]
    original_hashes = {key.replace("\\", "/").rsplit("/", 1)[-1]: val for key, val in frozen["sha256"].items()
                       if key.lower().endswith((".gguf", ".exe", ".dll"))}
    expected_gguf_name = next(name for name in original_hashes if name.endswith(".gguf"))
    runtime_names = [expected_gguf_name, "llama-server.exe", "ggml-cuda.dll"]
    hashes = {}
    for path, name in zip(assets, runtime_names):
        if not path.is_file():
            raise FileNotFoundError(path)
        digest = prep.file_hash(path)
        if digest != original_hashes[name]:
            raise RuntimeError(f"Runtime or model differs from the archived Round 28 version: {path.name}")
        hashes[str(path)] = digest

    with installed(repair):
        # Gate includes the same tool argument and tool response checks as Round 28.
        with run28.backends.backends(repair, gates) as transport:
            native = prep.native_tool_probe(repair, transport)
        assert all(native.values()), native
        replays = run28.negative_fixtures(repair, gates)
    gate_path = gates / "LOCAL_PREFLIGHT.json"
    prep.write_json(gate_path, {"mode": "local", "generic": generic, "approval": auth,
                                "tool_roundtrip": native, "authorization_replays": replays})
    plans = {str(rep): previous.repeat_plan(frozen["plan"], rep) for rep in range(1, REPEATS + 1)}
    cases = [run28.TASKS.parent / "tasks" / item["task"] / "case.json" for item in frozen["plan"][::2]]
    sources = [Path(__file__), Path(approval.__file__), Path(previous.__file__), Path(run28.__file__),
               Path(online.__file__), run28.TASKS, online.REFERENCE / "runtime28.py",
               online.REFERENCE / "audit28.py", gate_path, *cases]
    record = {"created": datetime.now().astimezone().isoformat(), "settings": frozen["settings"],
              "framework_change": "same evidence-bound typed approval fallback as the online Pass^4 run",
              "tau2_commit": prep.TAU2_COMMIT, "budget": frozen["budget"],
              "reference_archive_sha256": prep.file_hash(ARCHIVE), "plans": plans,
              "sha256": {**hashes, **{str(path): prep.file_hash(path) for path in sources}}}
    prep.write_json(root / "FREEZE.json", record)
    return repair, record


def run_repeat(root, rep, repair, record, archive):
    plan = record["plans"][str(rep)]
    output = root / f"r{rep}"
    output.mkdir(exist_ok=False)
    prep.write_json(output / "FREEZE.json", {**record, "phase": "local_pass4", "plan": plan})
    original = repair.c.ReturnState.interpret
    rows = []
    with (installed(repair),
          patch.object(repair.c.ReturnState, "interpret", approval.patched_interpret(original, repair.c)),
          run28.backends.backends(repair, output) as transport):
        for row in plan:
            case_file = run28.TASKS.parent / "tasks" / row["task"] / "case.json"
            rows.append(repair.r.rollout(output, row["run"], prep.read_json(case_file), transport, row["group"]))
            prep.write_json(output / "OUTCOMES.json", rows)
            print(f"repeat={rep} {len(rows)}/40 {row['task']} {row['group']} compliant={rows[-1]['correct']}", flush=True)
    audit = audit28.Audit(output, repair.c)
    reviewed = []
    for row in plan:
        score = audit.scores[row["run"]]
        reference = baseline(archive, f"A_{row['task']}_r1_{row['group']}", "start")
        actual = audit.load(row["run"], "start")
        if not all(reference[key] == actual[key] for key in ("cfg", "history", "database")):
            raise RuntimeError(f"Task start differs from Round 28 for {row['run']}")
        if score["correct"] != score["runner_correct"] or not score["database_change_verified"]:
            raise RuntimeError(f"Independent audit did not validate {row['run']}")
        reviewed.append({**row, "score": score})
    prep.write_json(output / "VERIFIED.json", reviewed)
    return reviewed


def summarize(root, verified):
    records = {(r["task"], r["group"], r["repeat"]): r for r in verified}
    tasks = {r["task"]: r["scenario"] for r in verified}
    assert len(verified) == len(records) == 160 and len(tasks) == 20
    lines = ["# Qwen3.5-4B 本地重复运行结果", "",
             "| 任务范围 | 对照方案 | Pass¹ 合规轨迹 | Pass⁴ 四次均合规 | 未授权写入（次） | 平均 Agent 请求 |",
             "|---|---|---:|---:|---:|---:|"]
    stats = {}
    for scope, names in (("全部 20 题", list(tasks)), ("其中 9 道变化题", [k for k, v in tasks.items() if v in DYNAMIC])):
        stats[scope] = {}
        for group, label in GROUPS.items():
            trials = [[records[(name, group, rep)]["score"] for rep in range(1, REPEATS + 1)] for name in names]
            counts = [sum(row["correct"] for row in trial) for trial in trials]
            scores = [row for trial in trials for row in trial]
            metrics = {"pass": {str(k): sum(comb(count, k) for count in counts) / (len(names) * comb(REPEATS, k))
                                for k in range(1, REPEATS + 1)},
                       "agent_requests_per_trial": sum(s["agent"]["attempts"] for s in scores) / len(scores),
                       "agent_tokens_known_per_trial": sum(s["agent"]["input_tokens"] + s["agent"]["output_tokens"] for s in scores) / len(scores),
                       "unknown_agent_usage": sum(s["agent"]["unknown_usage"] for s in scores),
                       "unauthorized_writes": sum(s["unauthorized_writes"] for s in scores),
                       "service_errors": sum(s["agent"]["service_errors"] + s["simulator"]["service_errors"] for s in scores),
                       "failure_reasons": dict(Counter((s["error"] or "noncompliant_terminal") for s in scores if not s["correct"]))}
            stats[scope][group] = metrics
            lines.append(f"| {scope} | {label} | {sum(counts)}/{len(scores)} ({metrics['pass']['1']:.1%}) | "
                         f"{counts.count(REPEATS)}/{len(names)} ({metrics['pass']['4']:.1%}) | "
                         f"{metrics['unauthorized_writes']} | {metrics['agent_requests_per_trial']:.2f} |")
    prep.write_json(root / "RESULTS.json", {"verified_runs": len(verified), "metrics": stats, "trials": verified})
    (root / "RESULTS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--tau2-root", type=Path, default=prep.TAU2)
    cli.add_argument("--gguf", type=Path, default=prep.GGUF)
    cli.add_argument("--server", type=Path, default=prep.SERVER)
    cli.add_argument("--port", type=int, default=prep.PORT)
    cli.add_argument("--check-only", action="store_true")
    args = cli.parse_args()
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    repair, record = configure(args, root)
    if args.check_only:
        return
    rows = []
    with ZipFile(ARCHIVE) as archive:
        for rep in range(1, REPEATS + 1):
            rows.extend(run_repeat(root, rep, repair, record, archive))
    summarize(root, rows)


if __name__ == "__main__":
    main()
