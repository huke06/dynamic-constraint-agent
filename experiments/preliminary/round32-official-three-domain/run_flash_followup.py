"""Wait for the active local baseline, then run the matched Flash pilot."""

import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys

from run import DOMAINS, HERE, write


def wait_for_baseline_process(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:
            return  # The process has already exited.
        raise ctypes.WinError(error)
    try:
        if kernel.WaitForSingleObject(handle, 0xFFFFFFFF) != 0:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def validate_baseline(root):
    result = read_json(root / "RESULTS.json")
    expected = sum(DOMAINS.values()) * 4
    if not result["complete"] or result["status"]["completed"] != expected or result["status"]["errors"]:
        raise RuntimeError("The baseline is incomplete; see its PROGRESS.json and ERRORS.json.")
    for domain, count in DOMAINS.items():
        actual = {path.name for path in (root / "formal").glob(f"{domain}-*.json")}
        intended = {f"{domain}-r{trial}-{index:03d}.json" for trial in range(1, 5) for index in range(count)}
        if actual != intended or result["domains"][domain]["trajectories"] != len(intended):
            raise RuntimeError(f"Inconsistent baseline archive for {domain}")
    return result


def compare(baseline, output):
    from run import TAU2

    os.environ["TAU2_DATA_DIR"] = str(TAU2 / "data")
    sys.path.insert(0, str(TAU2 / "src"))
    from tau2.metrics.agent_metrics import is_successful

    domains = {}
    for domain, count in DOMAINS.items():
        rows = []
        for index in range(count):
            name = f"{domain}-r1-{index:03d}.json"
            local = read_json(baseline / "formal" / name)
            flash = read_json(output / "formal" / name)
            keys = ("task_id", "trial", "seed")
            if any(local[key] != flash[key] for key in keys):
                raise RuntimeError(f"Mismatched paired traces for {name}")
            rows.append({
                "task_id": local["task_id"], "trace": name,
                "qwen_pass": is_successful(local["reward_info"]["reward"]),
                "flash_pass": is_successful(flash["reward_info"]["reward"]),
                "qwen_termination": local["termination_reason"], "flash_termination": flash["termination_reason"],
            })
        qwen = sum(row["qwen_pass"] for row in rows)
        flash = sum(row["flash_pass"] for row in rows)
        domains[domain] = {
            "tasks": count, "qwen_pass1": qwen / count, "flash_pass1": flash / count,
            "qwen_only": sum(row["qwen_pass"] and not row["flash_pass"] for row in rows),
            "flash_only": sum(row["flash_pass"] and not row["qwen_pass"] for row in rows),
            "rows": rows,
        }
    write(output / "MATCHED_PASS1.json", domains)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--baseline-pid", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Choose an unused output directory for the Flash follow-up")
    if not os.environ.get("DEEPSEEK_API_KEY"):
        parser.error("DEEPSEEK_API_KEY is required")

    print(f"Waiting for baseline process {args.baseline_pid}", flush=True)
    wait_for_baseline_process(args.baseline_pid)
    baseline_result = validate_baseline(args.baseline)
    print(json.dumps(baseline_result, ensure_ascii=False), flush=True)
    print("Starting the three-domain DeepSeek Flash Pass^1 pilot", flush=True)
    subprocess.run(
        [sys.executable, "-X", "utf8", "-u", str(HERE / "run_single_64k.py"),
         "--out", str(args.out), "--formal", "--airline-retail-first", "--deepseek-user", "--trials", "1"],
        check=True,
    )
    compare(args.baseline, args.out)


if __name__ == "__main__":
    main()
