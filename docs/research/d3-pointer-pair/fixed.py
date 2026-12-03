"""Replace each identical three-round region with a matched fixed-instruction CP-SAT control."""

import argparse
import json

from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.research.fixed_instruction_control import check_identity, solve_fixed
from scripts.reschedule_kernel import emit, greedy
from solver.count_bounds.replay import simulate_samples
from verification.memory_alias import MemLayout
from witness import build


def measure(packed, budget):
    slices = []
    tape = build(packed, slices)
    code = tape["instrs"]
    first, last = slices[0]
    old = code[first:last]
    assert len(slices) == 32 and all(code[a:b] == old for a, b in slices)
    graph = lift_tape(old, [MemLayout(10, 256, 16), ExtendedHeader(10, 256, 16)])
    source = [op.cycle for op in graph.ops]
    hint = min([source, greedy(graph)], key=max)
    fixed = solve_fixed(graph, hint, old, budget, workers=1, seed=0, time_limit=600)
    best = fixed.pop("bundles", None)
    chosen = best if best is not None else emit(graph, hint)
    check_identity(old, chosen)
    report = {
        "form": "packet" if packed else "control",
        "region_source": len(old),
        "region_hint": max(hint) + 1,
        "region_selected": len(chosen),
        "solver": fixed,
    }
    for a, b in reversed(slices):
        code[a:b] = chosen
    report["replay"] = simulate_samples(tape, seeds=(123, 9241))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deterministic-time", type=float, default=3)
    args = parser.parse_args()
    for packed in (False, True):
        print(json.dumps(measure(packed, args.deterministic_time), indent=2), flush=True)
