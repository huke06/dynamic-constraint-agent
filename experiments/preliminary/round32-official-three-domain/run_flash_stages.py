"""Finish Flash Pass¹ with telecom first, then append trials two to four."""

import argparse
from collections import Counter
import json
from math import comb
import os
from pathlib import Path
import shutil
import subprocess
import sys

from run import DOMAINS, HERE, TAU2, write


def run_stage(out, trials):
    command = [sys.executable, "-X", "utf8", "-u", str(HERE / "run_single_64k.py"),
               "--out", str(out), "--formal", "--deepseek-user", "--telecom-first",
               "--resume", "--trials", str(trials)]
    if trials == 4:
        command.append("--extend-pass1")
    subprocess.run(command, check=False)
    result = json.loads((out / "RESULTS.json").read_text(encoding="utf-8"))
    status = result["status"]
    expected = trials * sum(DOMAINS.values())
    if status["expected"] != expected or status["completed"] == 0 or status["completed"] + status["errors"] != expected:
        raise RuntimeError(f"Did not reach {expected} accounted attempts in {out}")
    return result


def save_stage(out, trials, result):
    os.environ["TAU2_DATA_DIR"] = str(TAU2 / "data")
    if str(TAU2 / "src") not in sys.path:
        sys.path.insert(0, str(TAU2 / "src"))
    from tau2.metrics.agent_metrics import is_successful

    summary = {}
    for domain, count in DOMAINS.items():
        if domain in result["domains"]:
            summary[domain] = {"official_pass": result["domains"][domain]["pass"]}
            continue
        wins = Counter()
        for path in (out / "formal").glob(f"{domain}-*.json"):
            row = json.loads(path.read_text(encoding="utf-8"))
            if is_successful(row["reward_info"]["reward"]):
                wins[row["task_id"]] += 1
        summary[domain] = {"pass_counting_runtime_errors_as_failures": {
            k: sum(comb(n, k) for n in wins.values()) / comb(trials, k) / count
            for k in range(1, trials + 1)
        }}
    write(out / f"STAGE_PASS{trials}.json", {"trials": trials, "status": result["status"], "domains": summary})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    one = run_stage(args.out, 1)
    for name in ("RESULTS.json", "RESULTS.md", "PROGRESS.json", "ERRORS.json"):
        path = args.out / name
        if path.is_file():
            shutil.copyfile(path, path.with_stem(f"{path.stem}_PASS1"))
    print("Pass^1:", save_stage(args.out, 1, one), flush=True)
    print("Appending trials 2-4; retaining trial 1 trajectories and failures", flush=True)
    four = run_stage(args.out, 4)
    print("Pass^4:", save_stage(args.out, 4, four), flush=True)


if __name__ == "__main__":
    main()
