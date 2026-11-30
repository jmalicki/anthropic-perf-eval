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

from generate_ssa_kernel import simulator_cycles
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
    return max(math.ceil((8 * engine["valu"] + engine["alu"]) / 60),
               math.ceil(engine["load"] / 2), math.ceil(engine["store"] / 2), engine["flow"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traces", type=Path, nargs="+")
    args = parser.parse_args()
    cache = {}
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "graph.json"
        for trace in args.traces:
            seed, experiment = json.loads(trace.read_text())
            rows = expand_plan(seed["plan"], rounds=16, n_groups=32, forest_height=10)
            results = []
            for trial in experiment["proposals"]:
                if trial.get("simulator_cycles") is None:
                    continue
                options = trial["build_options"]
                if not options.get("use_greedy"):
                    raise ValueError("expected a greedy trial")
                key = json.dumps([rows, options], sort_keys=True)
                if key not in cache:
                    instrs, _ = build_kernel_with_args(emission_plan=rows, output_json=str(out),
                                                      verbose=False, **options)
                    score = estimate(json.loads(out.read_text())["ssa_ops"])
                    cache[key] = (score, simulator_cycles(instrs)[0])
                score, actual = cache[key]
                results.append((score, actual, trial["simulator_cycles"]))
            best_score = min(score for score, _, _ in results)
            tied = [actual for score, actual, _ in results if score == best_score]
            close = [actual for score, actual, _ in results if score <= best_score + 1]
            print(trace.stem, "rows", len(results), "score", best_score,
                  "cycles at min", sorted(set(tied)), "best", min(y for _, y, _ in results),
                  "within one", (len(close), min(close), max(close)),
                  "historical mismatches", sum(y != old for _, y, old in results), flush=True)


if __name__ == "__main__":
    main()
