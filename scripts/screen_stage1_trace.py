"""Retrospective coarse ranking from logical opcodes in existing stage 1 trials.

Rebuild the graphs with the recorded cheap greedy configuration for validation.
The score reads only SSA engine and opcode fields. It uses neither the schedule
nor simulator results, and it never invokes the stage 2 CP-SAT scheduler.
"""

import argparse
import json
import math
import tempfile
from collections import Counter
from pathlib import Path

from generate_ssa_kernel import scored_cycle_counts
from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan


def estimate(ops):
    counts = Counter((op["engine"], op["opcode"]) for op in ops)
    engine = Counter()
    for (unit, opcode), amount in counts.items():
        if opcode != "const_choice":
            engine[unit] += amount
    # Assume select_choice on flow, ignore freely placed constants. A perfect
    # mix of vector and scalar arithmetic sustains 60 scalar slots per cycle.
    return max(
        math.ceil((8 * engine["valu"] + engine["alu"]) / 60),
        math.ceil(engine["load"] / 2),
        math.ceil(engine["store"] / 2),
        engine["flow"],
    )


def memory_stage(stages):
    for index in range(len(stages) - 1, 0, -1):
        stage = stages[index]
        if stage.get("source") == "memory" and "proposals" in stage:
            if "plan" in stage:
                return stage["plan"], stage["proposals"]
            # Older traces record the plan on the seed, accepted access trials or placement.
            # A rewrite-only stage changes build options but keeps the access rows.
            access_trials = [
                entry
                for entry in stages[:index]
                if "plan" in entry and entry.get("simulator_cycles", entry.get("best_cycles")) is not None
            ]
            winner = min(
                access_trials,
                default=stages[0],
                key=lambda entry: entry.get("simulator_cycles", entry.get("best_cycles")),
            )
            return winner["plan"], stage["proposals"]
    if len(stages) == 2 and "plan" in stages[0] and "proposals" in stages[1]:
        return stages[0]["plan"], stages[1]["proposals"]
    raise ValueError("expected a memory search stage with recorded proposals")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traces", type=Path, nargs="+")
    args = parser.parse_args()
    cache = {}
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "graph.json"
        for trace in args.traces:
            plan, proposals = memory_stage(json.loads(trace.read_text()))
            rows = expand_plan(plan, rounds=16, n_groups=32, forest_height=10)
            results = []
            for trial in proposals:
                if trial.get("simulator_cycles") is None:
                    continue
                options = trial["build_options"]
                if not options.get("use_greedy"):
                    raise ValueError("expected a greedy trial")
                key = json.dumps([rows, options], sort_keys=True)
                if key not in cache:
                    instrs, stats = build_kernel_with_args(
                        emission_plan=rows, output_json=str(out), verbose=False, **options
                    )
                    score = estimate(json.loads(out.read_text())["ssa_ops"])
                    cache[key] = (
                        score,
                        scored_cycle_counts(instrs, stats, values_only=options.get("values_only", True)),
                    )
                score, measured = cache[key]
                results.append((score, measured["cycles"], trial["simulator_cycles"]))
                print(trace.stem, "measurement", json.dumps(measured, sort_keys=True), flush=True)
            best_score = min(score for score, _, _ in results)
            tied = [actual for score, actual, _ in results if score == best_score]
            close = [actual for score, actual, _ in results if score <= best_score + 1]
            print(
                trace.stem,
                "rows",
                len(results),
                "score",
                best_score,
                "cycles at min",
                sorted(set(tied)),
                "best",
                min(y for _, y, _ in results),
                "within one",
                (len(close), min(close), max(close)),
                "historical mismatches",
                sum(y != old for _, y, old in results),
                flush=True,
            )


if __name__ == "__main__":
    main()
