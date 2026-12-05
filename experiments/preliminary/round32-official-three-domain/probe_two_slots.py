"""Probe longer contexts or concurrent native trajectories outside the formal batch."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import random
import sys
from threading import Barrier

import run as experiment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--context", type=int, choices=(32768, 65536), default=32768)
    parser.add_argument("--workers", type=int, choices=(1, 2), default=2)
    parser.add_argument("--long-airline", action="store_true", help="Retry airline task 2 with the official step limit")
    args = parser.parse_args()
    if args.long_airline and args.workers != 1:
        parser.error("--long-airline requires --workers 1")
    out = args.out.resolve()
    out.mkdir(parents=True)
    experiment.WORKERS = args.workers
    experiment.CONTEXT = args.context
    os.environ["TAU2_DATA_DIR"] = str(experiment.TAU2 / "data")
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    sys.path.insert(0, str(experiment.TAU2 / "src"))
    os.chdir(experiment.TAU2)

    from tau2.config import DEFAULT_MAX_STEPS
    from tau2.evaluator.evaluator import EvaluationType
    from tau2.run import load_tasks, run_task

    domains = ("airline",) if args.long_airline else ("airline", "retail")
    tasks = {domain: next(task for task in load_tasks(domain) if task.id == ("2" if args.long_airline else "0"))
             for domain in domains}
    steps = DEFAULT_MAX_STEPS if args.long_airline else experiment.PREFLIGHT_MAX_STEPS
    seed = random.Random(experiment.SEED).randint(0, 1000000)
    barrier = Barrier(args.workers)
    experiment.write(out / "CONFIG.json", {
        "workers": args.workers, "context_per_slot": experiment.CONTEXT, "seed": seed,
        "max_steps": steps,
        "tasks": {domain: task.id for domain, task in tasks.items()},
        "runner_sha256": experiment.digest(experiment.HERE / "run.py"),
        "model_sha256": experiment.digest(experiment.MODEL),
    })
    with experiment.local_server(out) as url, experiment.backend(out, url) as local:
        def evaluate(domain):
            local.run = domain
            barrier.wait(timeout=10)
            result = run_task(
                domain=domain, task=tasks[domain], agent=experiment.AGENT, user=experiment.USER,
                llm_agent=experiment.AGENT_MODEL, llm_user=experiment.USER_MODEL,
                llm_args_agent=dict(experiment.LOCAL_ARGS), llm_args_user=dict(experiment.LOCAL_ARGS),
                seed=seed, max_steps=steps, evaluation_type=EvaluationType.ALL,
            )
            experiment.write(out / f"{domain}.json", result.model_dump(mode="json"))
            return domain, {"reward": result.reward_info.reward, "termination": result.termination_reason.value,
                            "seconds": result.duration}

        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            results = dict(executor.map(evaluate, domains))
    experiment.write(out / "RESULTS.json", results)
    print(results, flush=True)


if __name__ == "__main__":
    main()
