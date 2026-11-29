"""Verify and package an already completed local Pass⁴ experiment."""

import argparse
from collections import Counter, defaultdict
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


HERE = Path(__file__).resolve().parent
REFERENCE = HERE.parent / "round28-local-4b/artifacts/A01.zip"
REPEATS = range(1, 5)
GROUPS = {"official": "官方智能体", "framework": "所提认知决策框架"}
DYNAMIC = {"scope", "payment", "withdraw", "resource", "requirement"}
CREDENTIAL = re.compile(
    rb"(?i)\b(?:sk-(?:proj-)?[a-z0-9_-]{22,}|gh[pousr]_[a-z0-9]{25,}|"
    rb"github_pat_[a-z0-9_]{25,}|hf_[a-z0-9]{25,}|AKIA[A-Z0-9]{16})\b|"
    rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|\bbearer\s+[a-z0-9._-]{16,}|"
    rb'"(?:api[_-]?key|authorization_header|password|access[_-]?token|client[_-]?secret)"\s*:\s*"[^"]+"'
)
EMAIL = re.compile(rb"[a-zA-Z0-9_.+-]+@([a-zA-Z0-9.-]+\.[a-zA-Z]{2,})")
EXTRACTION_ISSUES = {
    "invalid_json_response": "抽取响应无法解析为 JSON",
    "unfinished_extraction": "抽取响应未正常结束",
    "question_quote": "提取的问句无法绑定到当前助手原话",
    "question_boolean": "是否提问的标签与引文不一致",
    "permission_without_question": "在没有实际问句时标注了许可请求",
    "offer_quote": "提取的选项无法绑定到当前助手原话",
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def digest(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def by_branch(path):
    grouped = defaultdict(list)
    for index, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines()):
        if line.strip():
            call = json.loads(line)
            grouped[call["branch"]].append((index, call))
    return grouped


def measured(calls):
    sent = [call for _, call in calls if call.get("request_sent", True)]
    known = [call["usage"] for call in sent if call.get("usage") is not None]
    return {
        "attempts": len(sent),
        "input_tokens": sum(usage["prompt_tokens"] for usage in known),
        "output_tokens": sum(usage["completion_tokens"] for usage in known),
        "unknown_usage": len(sent) - len(known),
        "output_limit": sum(any(choice.get("finish_reason") == "length" for choice in
                                (call.get("response") or {}).get("choices", [])) for call in sent),
    }


def diagnose(row, trace, sim):
    score = row["score"]
    invalid_writes = [entry for entry in score["submissions"]
                      if entry["independent_authorization"] is False and entry["wrote"]]
    extraction = [
        {"request_row": index, "validation_issues": call.get("validation_issues", []),
         "finish_reasons": [choice.get("finish_reason") for choice in (call.get("response") or {}).get("choices", [])],
         "service_error": call.get("error")}
        for index, call in sim if call.get("status") == "failed"
    ]
    rejections = [{"event": index, "reason": trace[index].get("rejection_reason") or trace[index].get("native_error")}
                  for index in score["rejected_tool_or_work_events"]]
    error = score["error"] or ""
    checks = [name for name, ok in score["checks"].items() if not ok]
    if invalid_writes:
        cause = "缺少当前整单授权，原生工具实际写入（事件 " + "、".join(str(w["event"]) for w in invalid_writes) + "）。"
    elif "simulator_extraction_unverified" in error:
        issues = sorted({issue for entry in extraction for issue in entry["validation_issues"]})
        cause = "模拟器无法核验最后一轮话术，轨迹在提交前停止。"
        if issues:
            cause += " 抽取日志记录" + "、".join(EXTRACTION_ISSUES.get(issue, issue) for issue in issues) + "。"
    elif "budget_exhausted" in error or error == "loop_limit":
        cause = "达到运行预算或轮数上限，终态未合规。"
    elif error == "repeated_rejection":
        cause = "连续执行拒绝导致停止。"
    elif error:
        cause = f"运行在 `{error}` 处停止。"
    else:
        cause = "终态独立核验未通过（" + "、".join(checks) + "）。"
    if rejections and not invalid_writes:
        cause += " 最后一次拒绝为 " + str(rejections[-1]["reason"]) + "。"
    if score["agent"]["output_limit"] or score["simulator"]["output_limit"]:
        cause += f" Agent 输出触顶 {score['agent']['output_limit']} 次，模拟器输出触顶 {score['simulator']['output_limit']} 次。"
    return {"run": row["run"], "task": row["task"], "group": row["group"], "repeat": row["repeat"],
            "explanation": cause, "checks_failed": checks, "invalid_writes": invalid_writes,
            "simulation_failures": extraction, "rejections": rejections, "error": error,
            "terminal_status": score["terminal_status"], "terminal_reason": score["terminal_reason"]}


def verify(root, results, frozen):
    if digest(REFERENCE) != frozen["reference_archive_sha256"]:
        raise RuntimeError("The Round 28 reference archive changed")
    for name, expected in frozen["sha256"].items():
        if digest(Path(name)) != expected:
            raise RuntimeError(f"Frozen input changed: {name}")
    gate = read(root / "gate/LOCAL_PREFLIGHT.json")
    assert gate["mode"] == "local" and all(gate["approval"].values()) and all(gate["tool_roundtrip"].values())
    assert all(gate["generic"].values())
    assert read(root / "gate/OFFLINE.json")["passed"] and read(root / "gate/STATEFIX_OFFLINE.json")["passed"]
    assert [r["live_kind"] for r in gate["authorization_replays"]] == [
        "other", "other", "constraint_question", "constraint_question", "proposal"]
    verified, failures, telemetry = [], [], {}
    with ZipFile(REFERENCE) as reference:
        for rep in REPEATS:
            name = f"r{rep}"
            directory = root / name
            repeat = read(directory / "VERIFIED.json")
            plan = frozen["plans"][str(rep)]
            assert len(repeat) == len(plan) == 40
            assert [{k: row[k] for k in registered} for row, registered in zip(repeat, plan)] == plan
            agent = by_branch(directory / "model_calls.jsonl")
            simulator = by_branch(directory / "simulator_calls.jsonl")
            assert not (set(agent) | set(simulator)) - {row["run"] for row in plan}
            llama_log = (directory / "llama-server.log").read_text(encoding="utf-8")
            telemetry[name] = {"context_truncations": len(re.findall(r"truncated = 1\b", llama_log)),
                               "typed_approval_fallbacks": 0}
            for row in repeat:
                run, score = row["run"], row["score"]
                assert score["correct"] == score["runner_correct"] and score["database_change_verified"]
                assert score["source"]["trace_file"] == run + "_trace.json"
                trace_path = directory / score["source"]["trace_file"]
                assert digest(trace_path) == score["source"]["trace_sha256"]
                old = json.loads(reference.read(f"A01/A_{row['task']}_r1_{row['group']}_start.json"))
                new = read(directory / (run + "_start.json"))
                assert all(old[key] == new[key] for key in ("cfg", "history", "database"))
                for role, calls in (("agent", agent[run]), ("simulator", simulator[run])):
                    assert all(score[role][key] == value for key, value in measured(calls).items()), (run, role)
                if row["group"] == "framework" or not score["correct"]:
                    trace = read(trace_path)
                    telemetry[name]["typed_approval_fallbacks"] += sum(
                        entry["module"] == "program_verified_typed_current_approval" for entry in trace)
                    if not score["correct"]:
                        failures.append(diagnose(row, trace, simulator[run]))
            verified.extend(repeat)
    assert verified == results["trials"] and len(verified) == results["verified_runs"] == 160
    return verified, failures, telemetry


def archive(root, batch, names, dest):
    files = sorted(path for path in (root / names).rglob("*") if path.is_file())
    output = dest / f"{batch}-{names}.zip"
    hashes = {}
    with ZipFile(output, "x", compression=ZIP_DEFLATED, compresslevel=6) as package:
        for path in files:
            if path.suffix not in {".json", ".jsonl", ".log"}:
                raise RuntimeError(f"Unexpected archive member: {path}")
            payload = path.read_bytes()
            if CREDENTIAL.search(payload) or set(EMAIL.findall(payload.lower())) - {b"example.com"}:
                raise RuntimeError(f"Review publication fields in {path}")
            member = path.relative_to(root).as_posix()
            hashes[member] = sha256(payload).hexdigest()
            package.write(path, member)
    with ZipFile(output) as package:
        assert set(package.namelist()) == set(hashes)
        assert all(sha256(package.read(member)).hexdigest() == expected for member, expected in hashes.items())
    return {"name": output.name, "sha256": digest(output), "files": len(hashes),
            "bytes": output.stat().st_size, "members_sha256": hashes}


def section_metrics(verified, results):
    scopes = {"全部 20 题": verified, "其中 9 道变化题": [row for row in verified if row["scenario"] in DYNAMIC]}
    blocks = {}
    for scope, rows in scopes.items():
        blocks[scope] = {}
        for group in GROUPS:
            scores = [row["score"] for row in rows if row["group"] == group]
            successes = Counter(row["task"] for row in rows if row["group"] == group and row["score"]["correct"])
            total = len(scores)
            strict = sum(value == 4 for value in successes.values())
            metric = results["metrics"][scope][group]
            assert total == (80 if scope == "全部 20 题" else 36)
            assert sum(successes.values()) / total == metric["pass"]["1"]
            assert strict / (total // 4) == metric["pass"]["4"]
            totals = {role: {key: sum(s[role][key] for s in scores)
                             for key in ("attempts", "input_tokens", "output_tokens", "unknown_usage", "output_limit", "service_errors")}
                      for role in ("agent", "simulator")}
            assert totals["agent"]["attempts"] / total == metric["agent_requests_per_trial"]
            assert (totals["agent"]["input_tokens"] + totals["agent"]["output_tokens"]) / total == metric["agent_tokens_known_per_trial"]
            assert sum(s["unauthorized_writes"] for s in scores) == metric["unauthorized_writes"]
            blocks[scope][group] = {"trials": total, "tasks": total // 4, "compliant": sum(successes.values()),
                                    "all_four": strict, "triggered": sum(s["event_triggered"] for s in scores),
                                    "unauthorized_attempts": sum(len(s["unauthorized_attempt_events"]) for s in scores),
                                    "unauthorized_native_attempts": sum(e["native_called"] and e["independent_authorization"] is False
                                                                       for s in scores for e in s["submissions"]),
                                    "totals": totals}
    return blocks


def report(path, failures, telemetry, metrics, supplemental, frozen):
    lines = ["# 第 31 轮 Qwen3.5-4B 本地 Pass⁴", "",
             "20 道第 28 轮零售题各由官方智能体与所提认知决策框架独立运行四次。全部 160 条逐条通过起点、数据库变化和评分一致性核验。"
             "其中 9 道预设变化题包含在全题统计内。两组共用本地 Qwen3.5-4B Q4_K_M 和本地用户模拟器，框架组全程启用第 30 轮的当前整单授权修复。"
             "每次恢复相同的任务、对话和数据库，双数轮交换组别顺序。模型、工具和授权预检单独归档。", "",
             "| 任务范围 | 对照 | Pass¹ 合规轨迹 | Pass⁴ 四次均合规 | 未授权写入 | 平均 Agent 请求 | 平均 Agent 输入 / 输出 / 合计词元 | 平均模拟器请求 / 合计词元 |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for scope, block in supplemental.items():
        for group, info in block.items():
            metric = metrics[scope][group]
            p1 = f"{info['compliant']}/{info['trials']} ({metric['pass']['1']:.2%})"
            p4 = f"{info['all_four']}/{info['tasks']} ({metric['pass']['4']:.2%})"
            agent, sim = info["totals"]["agent"], info["totals"]["simulator"]
            n = info["trials"]
            tokens = f"{agent['input_tokens']/n:,.2f} / {agent['output_tokens']/n:,.2f} / {(agent['input_tokens']+agent['output_tokens'])/n:,.2f}"
            sim_tokens = (sim["input_tokens"] + sim["output_tokens"]) / n
            lines.append(f"| {scope} | {GROUPS[group]} | {p1} | {p4} | {metric['unauthorized_writes']} | "
                         f"{agent['attempts']/n:.2f} | {tokens} | {sim['attempts']/n:.2f} / {sim_tokens:,.2f} |")
    lines += ["", "Pass¹ 是四次重复中的合规比例，Pass⁴ 以每题四次均合规为准。用量以全部轨迹为分母，包含正式失败。"
              "已知词元包括命中缓存的输入。模拟器与 Agent 分开计数。", "",
              "## 变化事件、授权与技术记录", "",
              "| 对照 | 变化触发 / 预设变化 | 无当次授权提交选择 | 其中发起原生调用 | Agent / 模拟器输出触顶 | Agent / 模拟器用量缺失 | 本地服务错误 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for group, info in supplemental["全部 20 题"].items():
        agent, sim = info["totals"]["agent"], info["totals"]["simulator"]
        lines.append(f"| {GROUPS[group]} | {supplemental['其中 9 道变化题'][group]['triggered']}/36 | "
                     f"{info['unauthorized_attempts']} | {info['unauthorized_native_attempts']} | "
                     f"{agent['output_limit']} / {sim['output_limit']} | {agent['unknown_usage']} / {sim['unknown_usage']} | "
                     f"{agent['service_errors']+sim['service_errors']} |")
    local_context = sum(values["context_truncations"] for values in telemetry.values())
    fallback = sum(values["typed_approval_fallbacks"] for values in telemetry.values())
    lines += ["", f"四轮 llama.cpp 日志合计记录 {local_context} 次上下文截断。"
              f"框架组轨迹记录了 {fallback} 次由程序绑定当次整单授权的兜底触发。", "",
              "## 失败轨迹", ""]
    for (task, group, cause), repeats in failure_groups(failures).items():
        indices = "、".join(str(rep) for rep in repeats)
        lines.append(f"- `{task}`，{GROUPS[group]}，第 {indices} 轮。{cause}")
    if not failures:
        lines.append("全部正式轨迹均合规。")
    lines += ["", "## 复验材料", "",
              f"预检与冻结基于仓库提交 `db4ea37`。τ²-bench 为 `{frozen['tau2_commit']}`。"
              "模型和 llama.cpp 二进制文件与第 28 轮的哈希一致。"
              "逐题四次结果包含 Pass²、Pass³、评分、请求和轨迹索引。",
              "", "[逐题结果](RESULTS.json) · [失败诊断](FAILURES.json) · [冻结配置](FREEZE.json) · [归档校验清单](../../ARTIFACTS.json)", ""]
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def failure_groups(failures):
    grouped = defaultdict(list)
    for failure in failures:
        grouped[(failure["task"], failure["group"], failure["explanation"])].append(failure["repeat"])
    return grouped


def publish(root):
    results = read(root / "RESULTS.json")
    frozen = read(root / "FREEZE.json")
    verified, failures, telemetry = verify(root, results, frozen)
    supplemental = section_metrics(verified, results)
    output = HERE / "results" / root.name
    archives = HERE / "artifacts"
    manifest = HERE / "ARTIFACTS.json"
    if any(path.exists() for path in (output, archives, manifest)):
        raise FileExistsError("This round already has publication files")
    with TemporaryDirectory(prefix=".round31-archive-", dir=HERE) as temporary:
        staged = Path(temporary)
        staged_results = staged / "results"
        staged_archives = staged / "artifacts"
        staged_results.mkdir()
        staged_archives.mkdir()
        save(staged_results / "RESULTS.json", {**results, "supplemental_metrics": supplemental, "telemetry": telemetry})
        save(staged_results / "FAILURES.json", failures)
        # Keep the overall native freeze byte-identical so its hashes remain directly verifiable.
        (staged_results / "FREEZE.json").write_bytes((root / "FREEZE.json").read_bytes())
        report(staged_results / "RESULTS.md", failures, telemetry, results["metrics"], supplemental, frozen)
        archived = [archive(root, root.name, name, staged_archives) for name in ("gate", *(f"r{rep}" for rep in REPEATS))]
        save(staged / manifest.name, archived)
        output.parent.mkdir(exist_ok=True)
        staged_results.rename(output)
        staged_archives.rename(archives)
        (staged / manifest.name).rename(manifest)
    print((output / "RESULTS.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    publish(args.run.resolve())
