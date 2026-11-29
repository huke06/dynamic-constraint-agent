"""Rerun only the registered DeepSeek framework trajectory for R_RDB01."""
import argparse
from pathlib import Path

import run_online29 as online
from run29 import audit28, installed, prep, run28


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--baseline", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--tau2-root", type=Path, required=True)
    args = cli.parse_args()
    prep.TAU2 = args.tau2_root.resolve()
    baseline = args.baseline.resolve()
    old = prep.read_json(baseline / "A01" / "FREEZE.json")
    for path, digest in old["sha256"].items():
        if prep.file_hash(Path(path)) != digest:
            raise RuntimeError(f"The original online manifest no longer matches {path}")
    plan = [entry for entry in old["plan"] if entry["task"] == "R_RDB01" and entry["group"] == "framework"]
    assert len(plan) == 1
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    online.freeze(out, "targeted_same_version", plan, baseline / "gate" / "GATE.json")
    freeze = prep.read_json(out / "FREEZE.json")
    assert all(freeze[k] == old[k] for k in ("settings", "packages", "budget", "tau2_commit"))
    freeze["sha256"][str(Path(__file__).resolve())] = prep.file_hash(Path(__file__))
    freeze["baseline_freeze"] = prep.file_hash(baseline / "A01" / "FREEZE.json")
    prep.write_json(out / "FREEZE.json", freeze)
    repair = prep.prepare_sources()
    work = plan[0]
    cfg = prep.read_json(run28.TASKS.parent / "tasks" / work["task"] / "case.json")
    with installed(repair), online.online_backends(repair, out) as transport:
        outcome = repair.r.rollout(out, work["run"], cfg, transport, work["group"])
    prep.write_json(out / "OUTCOMES.json", [outcome])
    actual = audit28.Audit(out, repair.c)
    row = actual.scores[work["run"]]
    before = prep.read_json(baseline / "A01" / (work["run"] + "_start.json"))
    after = actual.load(work["run"], "start")
    assert all(before[k] == after[k] for k in ("history", "cfg", "database"))
    assert row["correct"] == row["runner_correct"] and row["database_change_verified"]
    prep.write_json(out / "VERIFIED.json", {"same_start_settings_and_sources": True, "score": row})
    print(f"Verified {work['run']}: compliant={row['correct']} requests={row['agent']['attempts']} error={row['error']}", flush=True)


if __name__ == "__main__":
    main()
