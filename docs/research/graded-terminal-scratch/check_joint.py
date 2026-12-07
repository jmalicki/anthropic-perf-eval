"""Verify the fixed-instruction bounds and physically replay matched CP-SAT results."""

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.kernel_lift import asap, condense, heights
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.research.retiming_windows import mandatory_window_floor, verify_mandatory_window_proof
from scripts.research.shallow_scratch_packets import replay
from scripts.reschedule_kernel import capacity_window_floor
from verification.memory_alias import load_kernel


def certify(graph, horizon):
    condensed = condense(graph)
    heads = asap(graph, condensed)
    tails = heights(graph, condensed)
    one_sided = capacity_window_floor(graph, heads, tails, set())
    lower = max(one_sided["bound"], max(h + t for h, t in zip(heads, tails, strict=True)))
    proof = mandatory_window_floor(graph, condensed, heads, tails, set(), set(), lower=lower, horizon=horizon)
    if proof is None:
        return {"one_sided": one_sided, "bound": lower}
    verify_mandatory_window_proof(graph, proof)
    return {
        "one_sided": one_sided,
        "bound": proof["bound"],
        "two_sided": {
            k: proof[k] for k in ("target", "first_tick", "last_tick", "engine", "available_slots", "required_issues")
        },
    }


def slots(code):
    return Counter((engine, tuple(slot)) for bundle in code for engine, issued in bundle.items() for slot in issued)


def checked_solve(tapes, label, groups, source):
    report = json.loads((tapes / f"{label}-cpsat.json").read_bytes())["cpsat"]
    if report["hit_wall_clock"] or report["status"] not in ("FEASIBLE", "OPTIMAL"):
        raise ValueError(f"{label}: incomplete reschedule")
    code = json.loads((tapes / f"{label}-retimed.json").read_bytes())["instrs"]
    if slots(code) != slots(source):
        raise ValueError(f"{label}: fixed instruction inventory changed")
    if len(code) != report["objective"]:
        raise ValueError(f"{label}: physical tape and solved makespan disagree")
    physical = replay(code, None, groups, 16)
    return {
        **{
            k: report[k]
            for k in ("objective", "bound", "status", "branches", "deterministic_time_budget", "deterministic_time")
        },
        "replayed_sha256": instruction_digest(code),
        "replay_cases_per_header": {str(r["header"]): r["cases"] for r in physical},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tapes", type=Path)
    parser.add_argument("--solves", action="store_true", help="also check the matched physical retiming results")
    parser.add_argument(
        "--strengthened", action="store_true", help="check the banked control solved with two-sided windows"
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = []
    for row in json.loads((args.tapes / "comparison.json").read_bytes()):
        groups = row["terminal_groups"]
        label = f"banks-{int(row['early_banks'])}-terminal-{len(groups)}"
        code, layout = load_kernel(str(args.tapes / f"{label}.json"))
        if len(code) != row["cycles"] or instruction_digest(code) != row["digest"]:
            raise ValueError(f"{label}: original tape mismatch")
        other = ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)
        graph = lift_tape(code, [layout, other])
        cert = certify(graph, len(code))
        result = {"arm": label, "cycles": len(code), "sha256": row["digest"], **cert}
        if args.solves:
            result["solve"] = checked_solve(args.tapes, label, groups, code)
        if args.strengthened and row["early_banks"] and not groups:
            strong = json.loads((args.tapes / "strong-cpsat.json").read_bytes())["cpsat"]
            verify_mandatory_window_proof(graph, strong["mandatory_window_floor"])
            result["strong_solve"] = checked_solve(args.tapes, "strong", groups, code)
        rows.append(result)
        print(json.dumps(result), flush=True)
    args.output.write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
