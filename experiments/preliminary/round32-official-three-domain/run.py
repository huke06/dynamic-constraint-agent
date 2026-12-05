"""Run the pinned official tau2 suite against a local llama.cpp server."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
from datetime import datetime
from hashlib import file_digest, sha256
import json
from pathlib import Path
import os
import random
import subprocess
import sys
import threading
import time
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[3]
TAU2 = WORKSPACE / "tools/tau2-official"
MODEL = WORKSPACE / "models/gguf/Qwen3.5-4B-Q4_K_M.gguf"
SERVER = WORKSPACE / "tools/llama.cpp-b10917/llama-server.exe"
TAU2_COMMIT = "f8de30c298689cbe0117d76a378e7315a17e5bd8"
DOMAINS = {"airline": 50, "retail": 114, "telecom": 114}
PORT = 18032
WORKERS = 1
PREFLIGHT_MAX_STEPS = 30
AGENT = "llm_agent"
USER = "user_simulator"
ALIAS = "qwen3.5-4b-q4-k-m"
AGENT_MODEL, USER_MODEL = (f"{ALIAS}/{role}" for role in ("agent", "user"))
LOCAL_ARGS = {"temperature": 0.0, "num_retries": 0}
SEED = 300
CONTEXT = 32768
DEEPSEEK_MODEL = "deepseek-flash"
DEEPSEEK_URL = "https://api.deepseek.com"


def digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def write(path, data):
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    temporary.replace(path)


@contextmanager
def local_server(out):
    import httpx

    base_url = f"http://127.0.0.1:{PORT}"
    args = [str(SERVER), "-m", str(MODEL), "-ngl", "99", "-fa", "on", "-c", str(CONTEXT * WORKERS),
            "-np", str(WORKERS), "--host", "127.0.0.1", "--port", str(PORT), "--alias", ALIAS,
            "--no-context-shift", "--chat-template-kwargs", '{"enable_thinking":false}']
    log = out / f"llama-server-{datetime.now():%Y%m%d-%H%M%S}.log"
    with log.open("wb") as stream, httpx.Client(base_url=base_url, trust_env=False, timeout=2) as probe:
        process = subprocess.Popen(args, stdout=stream, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"llama-server exited with code {process.returncode}. See {log}")
                try:
                    if probe.get("/health").raise_for_status().json()["status"] == "ok":
                        break
                except httpx.HTTPError:
                    time.sleep(0.5)
            else:
                raise TimeoutError(f"llama-server did not become ready. See {log}")
            yield base_url + "/v1"
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


@contextmanager
def backend(out, base_url, deepseek_user=False, *, agent_output_limit=1700):
    import httpx
    from litellm import ModelResponse
    from openai import OpenAI
    from tau2.utils import llm_utils

    local = threading.local()
    lock = threading.Lock()
    with ExitStack() as stack:
        client = stack.enter_context(OpenAI(base_url=base_url, api_key="local", max_retries=0, timeout=300,
                                            http_client=httpx.Client(trust_env=False, timeout=300)))
        user_client = client
        if deepseek_user:
            user_client = stack.enter_context(OpenAI(base_url=DEEPSEEK_URL, api_key=os.environ["DEEPSEEK_API_KEY"],
                                                     max_retries=0, timeout=300))
        log = stack.enter_context((out / "requests.jsonl").open("a", encoding="utf-8"))

        def completion(**kwargs):
            role = "user" if kwargs["model"] == DEEPSEEK_MODEL else kwargs["model"].rsplit("/", 1)[-1]
            arguments = {"model": ALIAS, "messages": kwargs["messages"], "temperature": kwargs["temperature"],
                         "max_tokens": agent_output_limit if role == "agent" else 2100}
            if kwargs.get("tools"):
                arguments.update(tools=kwargs["tools"], tool_choice=kwargs.get("tool_choice") or "auto")
            record = {"run": local.run, "role": role}
            endpoint = client
            if deepseek_user and role == "user":
                endpoint = user_client
                arguments.update(model=DEEPSEEK_MODEL, extra_body={"thinking": {"type": "disabled"}})
            if deepseek_user:
                record["model"] = arguments["model"]
            for attempt in range(1, 3):
                started = time.perf_counter()
                row = {**record, "attempt": attempt}
                try:
                    reply = endpoint.chat.completions.create(**arguments)
                    response = reply.model_dump(exclude_none=True)
                    row.update(status="ok", usage=response.get("usage"),
                               finish_reason=reply.choices[0].finish_reason, response_id=reply.id)
                    return ModelResponse(**response)
                except Exception as error:
                    status = getattr(error, "status_code", None)
                    row.update(status="error", error=type(error).__name__, http_status=status)
                    if attempt == 2 or (status is not None and status < 500 and status not in (408, 429)):
                        raise
                finally:
                    row["seconds"] = round(time.perf_counter() - started, 4)
                    with lock:
                        log.write(json.dumps(row) + "\n")
                        log.flush()
            raise AssertionError("Unreachable")

        with patch.object(llm_utils, "completion", completion), patch.object(llm_utils, "get_response_cost", lambda _: 0.0):
            yield local


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--formal", action="store_true", help="Continue into the full suite after preflight")
    scheduling = parser.add_mutually_exclusive_group()
    scheduling.add_argument("--airline-retail-first", action="store_true", help="Schedule all airline and retail trials before telecom")
    scheduling.add_argument("--telecom-first", action="store_true", help="Schedule all telecom trials before airline and retail")
    parser.add_argument("--deepseek-user", action="store_true", help="Use DeepSeek Flash for the official user simulator")
    parser.add_argument("--trials", type=int, choices=(1, 4), default=4)
    parser.add_argument("--domain", choices=DOMAINS, help="Run and report only the selected domain")
    parser.add_argument("--extend-pass1", action="store_true", help="Reuse the saved first trial in a four-trial run")
    args = parser.parse_args()
    if args.extend_pass1 and not (args.resume and args.deepseek_user and args.trials == 4 and args.domain is None):
        parser.error("--extend-pass1 requires --resume --deepseek-user --trials 4 across all domains")
    if args.deepseek_user and not os.environ.get("DEEPSEEK_API_KEY"):
        parser.error("--deepseek-user requires DEEPSEEK_API_KEY")
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=args.resume)

    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    assert subprocess.check_output(["git", "-C", str(TAU2), "rev-parse", "HEAD"], text=True).strip() == TAU2_COMMIT
    dirty = subprocess.check_output(["git", "-C", str(TAU2), "status", "--porcelain", "--untracked-files=no"], text=True)
    if dirty.strip():
        raise RuntimeError("The official source checkout has tracked modifications")
    os.environ["TAU2_DATA_DIR"] = str(TAU2 / "data")
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    sys.path.insert(0, str(TAU2 / "src"))
    os.chdir(TAU2)

    from loguru import logger
    from tau2.config import DEFAULT_MAX_ERRORS, DEFAULT_MAX_STEPS
    from tau2.data_model.simulation import Results, SimulationRun
    from tau2.evaluator.evaluator import EvaluationType
    from tau2.metrics.agent_metrics import compute_metrics, is_successful
    from tau2.run import get_info, load_tasks, run_task

    logger.remove()
    logger.add(sys.stderr, level="ERROR")
    tasks = {domain: load_tasks(domain) for domain in DOMAINS}
    assert {domain: len(rows) for domain, rows in tasks.items()} == DOMAINS
    selected = {args.domain: tasks[args.domain]} if args.domain else tasks
    seed_rng = random.Random(SEED)
    seeds = [seed_rng.randint(0, 1000000) for _ in range(args.trials)]
    config = {"agent": AGENT, "user": USER, "llm_agent": AGENT_MODEL,
              "llm_user": DEEPSEEK_MODEL if args.deepseek_user else USER_MODEL,
              "llm_args_agent": dict(LOCAL_ARGS), "llm_args_user": dict(LOCAL_ARGS),
              "max_steps": DEFAULT_MAX_STEPS, "max_errors": DEFAULT_MAX_ERRORS}
    plan = {"tau2_commit": TAU2_COMMIT, "seed": SEED, "trial_seeds": seeds, "config": config,
            "model_sha256": digest(MODEL), "server_sha256": digest(SERVER),
            "cuda_sha256": digest(SERVER.with_name("ggml-cuda.dll")), "runner_sha256": digest(Path(__file__)),
            "workers": WORKERS, "context_per_slot": CONTEXT, "context_total": CONTEXT * WORKERS,
            "preflight_max_steps": PREFLIGHT_MAX_STEPS,
            "thinking": False, "agent_output_limit": 1700,
            "user_output_limit": 2100, "evaluation": EvaluationType.ALL.value,
            "task_ids": {domain: [row.id for row in rows] for domain, rows in tasks.items()},
            "task_definition_hashes": {domain: sha256("\n".join(row.model_dump_json() for row in rows).encode()).hexdigest()
                                       for domain, rows in tasks.items()}}
    if args.deepseek_user:
        plan["user_api"] = {"base_url": DEEPSEEK_URL, "model": DEEPSEEK_MODEL, "thinking": "disabled"}
    reference = HERE.parent / "round28-local-4b/MAIN_RESULTS.json"
    round28 = json.loads(reference.read_text(encoding="utf-8"))["freeze"]["file_sha256"]
    assert [plan[k] for k in ("model_sha256", "server_sha256", "cuda_sha256")] == [
        round28[name] for name in (MODEL.name, SERVER.name, "ggml-cuda.dll")]
    freeze_path = root / "FREEZE.json"
    if args.resume:
        frozen = json.loads(freeze_path.read_text(encoding="utf-8"))
        # The predecessor differs by this scheduling option and its provenance record.
        previous_runners = {"5ab55f5b84f2eba141fcdb98a7a5aa12e7165ff866d77d03605afa599e945ca6",
                            "fb1c8bb42c4ce9913fe98142ccb367d8e67b0785d45637eee5e8ad6a24ed1955"}
        if args.deepseek_user:
            previous_runners = {"5ab269bfc7af6ff001a572464f4dbb8569539e21cb5b6f07d0e99c7a08796d79",
                                "2464e4ec65be1241d031c11a34f9f657cb01b5e469a89db0a6ef03282cf7c26e"}
        if args.extend_pass1 and frozen["trial_seeds"] == seeds[:1]:
            expected_prefix = {**plan, "trial_seeds": seeds[:1], "runner_sha256": frozen["runner_sha256"]}
            if frozen != expected_prefix or frozen["runner_sha256"] not in previous_runners | {plan["runner_sha256"]}:
                raise RuntimeError("The first-trial configuration does not match the expanded batch")
            write(root / "FREEZE_PASS1.json", frozen)
            write(freeze_path, plan)
            frozen = plan
        if frozen != plan and (frozen["runner_sha256"] not in previous_runners
                               or frozen != {**plan, "runner_sha256": frozen["runner_sha256"]}):
            raise RuntimeError("Resume refused because frozen inputs differ")
    else:
        write(freeze_path, plan)

    info = {domain: get_info(domain=domain, num_trials=args.trials, seed=SEED, **config) for domain in DOMAINS}
    jobs = [(domain, trial, task) for trial in range(args.trials) for domain, rows in selected.items() for task in rows]
    if args.airline_retail_first or args.telecom_first:
        order = ("telecom", "airline", "retail") if args.telecom_first else ("airline", "retail", "telecom")
        jobs.sort(key=lambda job: order.index(job[0]))
        write(root / "SCHEDULING.json", {
            "domain_order": order,
            "frozen_runner_sha256": (frozen if args.resume else plan)["runner_sha256"],
            "effective_runner_sha256": plan["runner_sha256"],
        })
    probes = [(domain, 0, rows[0]) for domain, rows in selected.items()]
    total = len(jobs)

    with local_server(root) as url, backend(root, url, args.deepseek_user) as local:
        def evaluate(domain, trial, task, directory, max_steps=None):
            stem = f"{domain}-r{trial+1}-{tasks[domain].index(task):03d}"
            path = directory / f"{stem}.json"
            if path.is_file():
                cached = SimulationRun.model_validate_json(path.read_text(encoding="utf-8"))
                assert (cached.task_id, cached.trial, cached.seed) == (task.id, trial, seeds[trial])
                return domain, cached
            local.run = f"{directory.name}/{stem}"
            settings = config if max_steps is None else {**config, "max_steps": max_steps}
            simulation = run_task(domain=domain, task=task, seed=seeds[trial], evaluation_type=EvaluationType.ALL, **settings)
            simulation.trial = trial
            write(path, simulation.model_dump(mode="json"))
            return domain, simulation

        gate = root / "preflight"
        gate.mkdir(exist_ok=True)
        if not (gate / "GATE.json").exists():
            checks = {}
            for domain, trial, task in probes:
                _, simulation = evaluate(domain, trial, task, gate, max_steps=PREFLIGHT_MAX_STEPS)
                tools = sum(len(getattr(message, "tool_calls", None) or []) for message in simulation.messages)
                assert simulation.reward_info is not None and tools > 0, (domain, task.id, tools)
                checks[domain] = {"task_id": task.id, "official_reward": simulation.reward_info.reward,
                                  "termination": simulation.termination_reason.value, "tool_calls": tools}
            write(gate / "GATE.json", checks)
            print("Preflight passed:", checks, flush=True)
        if not args.formal:
            return

        formal = root / "formal"
        formal.mkdir(exist_ok=True)
        status = {"expected": total, "completed": 0, "errors": 0, "by_domain": dict.fromkeys(selected, 0)}
        output = {domain: [] for domain in selected}
        errors_path = root / "ERRORS.json"
        preserve_errors = args.resume and args.deepseek_user and (args.telecom_first or args.domain or args.extend_pass1)
        errors = json.loads(errors_path.read_text(encoding="utf-8")) if preserve_errors and errors_path.exists() else []
        failed_jobs = {(row["domain"], row["trial"], row["task_id"]) for row in errors}
        status["errors"] = len(errors)
        with ThreadPoolExecutor(max_workers=WORKERS) as executor:
            pending = {executor.submit(evaluate, *job, formal): job for job in jobs
                       if (job[0], job[1], job[2].id) not in failed_jobs}
            for future in as_completed(pending):
                domain, trial, task = pending[future]
                try:
                    _, outcome = future.result()
                except Exception as error:
                    errors.append({"domain": domain, "trial": trial, "task_id": task.id,
                                   "type": type(error).__name__, "error": str(error)})
                    status["errors"] += 1
                    write(errors_path, errors)
                else:
                    output[domain].append(outcome)
                    status["completed"] += 1
                    status["by_domain"][domain] += 1
                write(root / "PROGRESS.json", status)
                print(f"{status['completed']}/{total} completed, {status['errors']} errors", flush=True)

    results = {}
    for domain, rows in output.items():
        if len(rows) != args.trials * DOMAINS[domain]:
            continue
        unique = {(row.task_id, row.trial) for row in rows}
        assert unique == {(task.id, trial) for task in tasks[domain] for trial in range(args.trials)}
        official = Results(info=info[domain], tasks=tasks[domain],
                           simulations=sorted(rows, key=lambda row: (row.task_id, row.trial)))
        metrics = compute_metrics(official)
        write(root / f"{domain}.json", official.model_dump(mode="json"))
        counts = Counter(row.task_id for row in rows if is_successful(row.reward_info.reward))
        results[domain] = {"tasks": DOMAINS[domain], "trajectories": len(rows), "successes": sum(counts.values()),
                           "average_reward": metrics.avg_reward, "pass": metrics.pass_hat_ks,
                           "terminations": dict(Counter(row.termination_reason.value for row in rows))}
        if args.trials == 4:
            results[domain]["all_four"] = sum(count == 4 for count in counts.values())
    write(root / "RESULTS.json", {"complete": len(results) == len(selected), "status": status, "domains": results})
    title = "τ²-bench 三域 DeepSeek Flash 用户对照" if args.deepseek_user else "第 32 轮 τ²-bench 三域官方流程本地复现"
    user_backend = "DeepSeek Flash" if args.deepseek_user else "本地 Qwen3.5-4B Q4_K_M"
    columns = ["Pass¹", "Pass²", "Pass³", "Pass⁴"][:args.trials]
    lines = [f"# {title}", "",
             f"Agent 与用户模拟器使用官方实现，模型分别为本地 Qwen3.5-4B Q4_K_M 和 {user_backend}。"
             "使用固定版本的公开测试集、原生工具、原生评估器及 Pass 指标。", "",
             f"正式轨迹完成 {status['completed']}/{total} 条，运行异常 {status['errors']} 条。"
             f"只有完成该领域全部 {args.trials} 次重复才列出成绩。", "",
             "| 领域 | 任务 | 轨迹 | " + " | ".join(columns) + " |",
             "|---|---:|---:|" + "---:|" * args.trials]
    for domain, row in results.items():
        scores = " | ".join(f"{row['pass'][k]:.2%}" for k in range(1, args.trials + 1))
        lines.append(f"| {domain} | {row['tasks']} | {row['trajectories']} | {scores} |")
    (root / "RESULTS.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    if errors:
        raise SystemExit("Some trajectories could not be evaluated. See ERRORS.json.")


if __name__ == "__main__":
    run()
