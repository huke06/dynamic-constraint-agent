"""Replay the Flash batch runtime errors with one changed budget per domain."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import run as experiment


BUDGETS = {"airline": (65536, 3400), "retail": (73728, 1700)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    source = args.source.resolve()
    root = args.out.resolve()
    freeze_path = source / "FREEZE.json"
    freeze = json.loads(freeze_path.read_text(encoding="utf-8"))
    errors = json.loads((source / "ERRORS.json").read_text(encoding="utf-8"))
    if len(errors) != 5 or {(e["domain"], e["type"]) for e in errors} != {
        ("airline", "JSONDecodeError"), ("retail", "BadRequestError")
    }:
        raise RuntimeError("Source runtime errors differ from the five registered cases")
    if not os.environ.get("DEEPSEEK_API_KEY") or freeze["user_api"]["model"] != experiment.DEEPSEEK_MODEL:
        raise RuntimeError("The registered Flash endpoint is required")
    for key, file in (("model_sha256", experiment.MODEL), ("server_sha256", experiment.SERVER),
                      ("cuda_sha256", experiment.SERVER.with_name("ggml-cuda.dll"))):
        if experiment.digest(file) != freeze[key]:
            raise RuntimeError(f"Runner asset differs from source: {file.name}")
    git = ["git", "-C", str(experiment.TAU2)]
    if (subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip() != freeze["tau2_commit"]
            or subprocess.check_output([*git, "status", "--porcelain", "--untracked-files=no"], text=True).strip()):
        raise RuntimeError("Official checkout differs from the source batch")
    root.mkdir(parents=True)
    experiment.write(root / "PLAN.json", {
        "source": str(source), "source_freeze_sha256": experiment.digest(freeze_path),
        "runner_sha256": experiment.digest(Path(__file__)), "backend_sha256": experiment.digest(Path(experiment.__file__)),
        "config": freeze["config"], "workers": 1, "budgets": BUDGETS, "registered_errors": errors,
    })
    os.environ["TAU2_DATA_DIR"] = str(experiment.TAU2 / "data")
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    sys.path.insert(0, str(experiment.TAU2 / "src"))
    os.chdir(experiment.TAU2)
    from hashlib import sha256
    from tau2.evaluator.evaluator import EvaluationType
    from tau2.metrics.agent_metrics import is_successful
    from tau2.run import load_tasks, run_task

    experiment.WORKERS = 1
    experiment.PORT = 18033
    outcomes = []
    for domain, (context, output_limit) in BUDGETS.items():
        tasks = load_tasks(domain)
        if sha256("\n".join(task.model_dump_json() for task in tasks).encode()).hexdigest() != freeze["task_definition_hashes"][domain]:
            raise RuntimeError(f"Task definitions differ for {domain}")
        domain_dir = root / domain
        domain_dir.mkdir()
        experiment.CONTEXT = context
        with (experiment.local_server(domain_dir) as url,
              experiment.backend(domain_dir, url, deepseek_user=True, agent_output_limit=output_limit) as local):
            for error in errors:
                if error["domain"] != domain:
                    continue
                index, task = next((i, task) for i, task in enumerate(tasks) if task.id == error["task_id"])
                trial = error["trial"]
                local.run = f"{domain}-r{trial+1}-{index:03d}"
                record = {"trace": local.run, "domain": domain, "task_id": task.id, "trial": trial,
                          "seed": freeze["trial_seeds"][trial], "context": context, "agent_output_limit": output_limit}
                try:
                    row = run_task(domain=domain, task=task, seed=record["seed"],
                                   evaluation_type=EvaluationType.ALL, **freeze["config"])
                    row.trial = trial
                    experiment.write(domain_dir / f"{local.run}.json", row.model_dump(mode="json"))
                    reward = row.reward_info.reward
                    record.update(reward=reward, passed=is_successful(reward), termination=row.termination_reason.value,
                                  duration_seconds=row.duration)
                except Exception as error:
                    record.update(error_type=type(error).__name__, error=str(error))
                outcomes.append(record)
                experiment.write(root / "OUTCOMES.json", outcomes)
                print(json.dumps(record, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
