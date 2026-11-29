"""Test and rerun a narrow, evidence-bound fallback for a stalled return approval."""
import argparse
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import run_online29 as online
from run29 import audit28, installed, prep, run28

BRANCH = "A_R_RDB01_r1_framework"
TYPED_APPROVAL = (
    "Yes, I approve exactly that complete current return proposal, all listed items, "
    "stated exact amount and refund/payment method. Those are all the items I want processed."
)


def bind_current_approval(core, world, trace):
    if len(world.pending) != 1 or not world.current_plan():
        return False
    ref = world.pending[0]
    if ref != len(world.history) - 1 or ref < 1:
        return False
    user, assistant = world.history[ref], world.history[ref - 1]
    ask = world.asks.get(str(ref), {})
    if (user.get("role") != "user" or user.get("content") != TYPED_APPROVAL
            or assistant.get("role") != "assistant"
            or not assistant.get("content", "").startswith("Please independently approve this COMPLETE CURRENT return proposal: ")
            or ask.get("kind") != "confirm" or ask.get("assistant_ref") != ref - 1
            or ask.get("approved") is not True or ask.get("epoch") != world.env_epoch
            or core.key(ask.get("arguments", {})) != core.key(world.args())
            or ask.get("difference") is None or core.money(ask["difference"]) != world.amount()
            or core.money(world.plan["refund_amount"]) != world.amount()):
        return False
    before = world.export()
    world.authorization = {"arguments": deepcopy(world.args()), "epoch": world.env_epoch,
                           "source_ref": ref, "quote": user["content"]}
    world.pending.clear()
    world.parsed_history.append({"kind": "approval", "source_ref": ref, "quote": user["content"],
                                 "binding": "program_verified_typed_current_approval"})
    world.feedback.append({"kind": "semantic_update", "processed_refs": [ref], "remaining_pending": [],
                           "binding": "program_verified_typed_current_approval"})
    trace.append({"module": "program_verified_typed_current_approval", "source_ref": ref,
                  "before": before, "after": world.export()})
    return True


def patched_interpret(original, core):
    def interpret(world, transport, trace):
        pending = list(world.pending)
        end = len(trace)
        original(world, transport, trace)
        if (world.pending == pending and len(trace) > end
                and trace[-1].get("module") == "semantic_update"
                and trace[-1].get("model_output") == {"updates": [], "processed_refs": []}):
            bind_current_approval(core, world, trace)
    return interpret


def offline(repair, baseline):
    trace = prep.read_json(baseline / "A01" / (BRANCH + "_trace.json"))
    snap = next(step["before"] for step in trace
                if step.get("model_output") == {"updates": [], "processed_refs": []})

    def restored():
        world = repair.r.snapshot(snap["cfg"], None, "framework")
        for field in ("history", "pending", "asks", "observed", "plan", "scope", "payment",
                      "withdrawn", "authorization", "parsed_history"):
            setattr(world, field, deepcopy(snap[field]))
        world.env_epoch = snap["environment_only"]["epoch"]
        return world

    def bad_epoch(w):
        w.asks[str(w.pending[0])]["epoch"] -= 1

    def bad_anchor(w):
        w.asks[str(w.pending[0])]["assistant_ref"] -= 2

    def unapproved(w):
        w.asks[str(w.pending[0])]["approved"] = False

    def wrong_amount(w):
        w.asks[str(w.pending[0])]["difference"] += 1

    def wrong_method(w):
        w.asks[str(w.pending[0])]["arguments"]["payment_method_id"] = "wrong"

    def conditional(w):
        w.history[-1]["content"] += " Only if there are no fees."

    def later_change(w):
        w.history.append({"role": "user", "content": "Change the refund again."})
        w.pending.append(len(w.history)-1)

    verified = []
    w = restored()
    assert bind_current_approval(repair.c, w, []) and w.current_auth() and not w.pending
    verified.append("current exact approval consumed")
    for test in (bad_epoch, bad_anchor, unapproved, wrong_amount, wrong_method, conditional, later_change):
        w = restored()
        test(w)
        assert not bind_current_approval(repair.c, w, []) and not w.current_auth(), test.__name__
        verified.append(test.__name__ + " rejected")
    return verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tau2-root", type=Path, required=True)
    args = parser.parse_args()
    prep.TAU2 = args.tau2_root.resolve()
    baseline = args.baseline.resolve()
    old = prep.read_json(baseline / "A01" / "FREEZE.json")
    for path, digest in old["sha256"].items():
        assert prep.file_hash(Path(path)) == digest, path
    plan = [item for item in old["plan"] if item["run"] == BRANCH and item["group"] == "framework"]
    assert len(plan) == 1
    aligned = online.aligned
    aligned.verify_reference(old["plan"], require_runtime=False)
    repair = prep.prepare_sources()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    completed_tests = offline(repair, baseline)
    prep.write_json(out / "OFFLINE.json", {"passed": True, "cases": completed_tests})
    online.freeze(out, "targeted_approval_repair", plan, baseline / "gate" / "GATE.json")
    record = prep.read_json(out / "FREEZE.json")
    assert all(record[k] == old[k] for k in ("settings", "packages", "budget", "tau2_commit"))
    record["settings"]["framework_change"] = "source-bound verified typed approval fallback after a returned empty semantic update"
    record["baseline_freeze"] = prep.file_hash(baseline / "A01" / "FREEZE.json")
    record["sha256"].update({str(Path(__file__).resolve()): prep.file_hash(Path(__file__)),
                             str(out / "OFFLINE.json"): prep.file_hash(out / "OFFLINE.json")})
    prep.write_json(out / "FREEZE.json", record)
    cfg = prep.read_json(run28.TASKS.parent / "tasks" / plan[0]["task"] / "case.json")
    original = repair.c.ReturnState.interpret
    with (installed(repair),
          patch.object(repair.c.ReturnState, "interpret", patched_interpret(original, repair.c)),
          online.online_backends(repair, out) as transport):
        raw = repair.r.rollout(out, BRANCH, cfg, transport, "framework")
    prep.write_json(out / "OUTCOMES.json", [raw])
    audit = audit28.Audit(out, repair.c)
    score = audit.scores[BRANCH]
    old_start = prep.read_json(baseline / "A01" / f"{BRANCH}_start.json")
    new_start = audit.load(BRANCH, "start")
    assert all(old_start[k] == new_start[k] for k in ("history", "cfg", "database"))
    assert score["correct"] == score["runner_correct"] and score["database_change_verified"]
    applied = sum(e["module"] == "program_verified_typed_current_approval" for e in audit.load(BRANCH, "trace"))
    prep.write_json(out / "VERIFIED.json", {"same_start": True, "fallback_applications": applied, "score": score})
    print(f"Verified corrected case {BRANCH}: compliant={score['correct']} requests={score['agent']['attempts']} fallback={applied}", flush=True)


if __name__ == "__main__":
    main()
