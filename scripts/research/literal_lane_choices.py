"""Choose constant broadcast lanes that fit the free LOAD and FLOW slots of a native tape."""

import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from copy import deepcopy
import json
import math
from pathlib import Path

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.inspect_schedule import slot_effects
from scripts.research.broadcast_carriers import discover
from scripts.research.solver_budget import budget_stop


def _accesses(program):
    reads, writes = defaultdict(list), defaultdict(list)
    barriers = []
    for tick, bundle in enumerate(program):
        if any(op[0] in {"pause", "halt"} for op in bundle.get("flow", ())):
            barriers.append(tick)
        for engine, slots in bundle.items():
            for slot in slots:
                dst, src = slot_effects(engine, slot)
                for groups, index in ((dst, writes), (src, reads)):
                    for start, count in groups:
                        for word in range(start, start + count):
                            index[word].append(tick)
    return reads, writes, barriers


def _window(tick, reads, writes, barriers, length):
    """Preserve all fixed reads, writes and end-of-bundle pause observations."""
    lo, hi = 0, length - 1
    r = bisect_right(reads, tick)
    if r:
        lo = max(lo, reads[r - 1])  # the preceding read may coissue with this write
    if r < len(reads):
        hi = min(hi, reads[r] - 1)
    w = bisect_left(writes, tick)
    if w:
        lo = max(lo, writes[w - 1] + 1)
    if w + 1 < len(writes):
        hi = min(hi, writes[w + 1] - 1)
    p = bisect_left(barriers, tick)
    if p:
        lo = max(lo, barriers[p - 1] + 1)
    if p < len(barriers):
        hi = min(hi, barriers[p])
    return lo, hi


def materialize(kernel, deterministic_time=2.0):
    """Select full replacements and issue their individual lanes in the original scratch homes."""
    from ortools.sat.python import cp_model

    if not math.isfinite(deterministic_time) or deterministic_time <= 0:
        raise ValueError("deterministic_time must be finite and positive")
    program = kernel["instrs"]
    sites, _ = discover(kernel)
    literals = [s for s in sites if s["source_value"] is not None]
    reads, writes, barriers = _accesses(program)
    # Initial scratch is zero. A word never written by the input also remains zero
    # after the rewrite since all our writes target an original broadcast destination.
    zero = next((a for a in range(SCRATCH_SIZE) if a not in writes), None)
    model = cp_model.CpModel()
    placements, by_slot, choices = [], defaultdict(list), []
    previous_lane = {}
    site_windows = []
    for site in literals:
        tick, index = site["pc"], site["slot"]
        replace = model.new_bool_var(f"replace_{tick}_{index}")
        choices.append(replace)
        earliest, latest = tick, tick
        free_slots = set()
        for offset in range(VLEN):
            word = site["dest"] + offset
            lo, hi = _window(tick, reads[word], writes[word], barriers, len(program))
            earliest, latest = min(earliest, lo), max(latest, hi)
            alternatives = []
            for t in range(lo, hi + 1):
                if not any(name != "debug" for name in program[t]):  # frozen machine cycle accounting
                    continue
                for engine in ("load", "flow"):
                    if engine == "flow" and zero is None:
                        continue
                    if len(program[t].get(engine, ())) >= SLOT_LIMITS[engine]:
                        continue
                    lit = model.new_bool_var(f"{tick}_{index}_{word}_{engine}_{t}")
                    free_slots.add((t, engine))
                    alternatives.append((t, lit))
                    by_slot[t, engine].append(lit)
                    placements.append((lit, t, engine, word, site["source_value"]))
            model.add(sum(lit for _, lit in alternatives) == replace)
            issue = (1 - replace) * tick + sum(t * lit for t, lit in alternatives)
            # Consecutive movable writers must keep their order even if the
            # shared word has no reader between their original issue cycles.
            if word in previous_lane:
                model.add(previous_lane[word] < issue)
            previous_lane[word] = issue
        site_windows.append(
            {
                "pc": tick,
                "slot": index,
                "first": earliest,
                "last": latest,
                "available_scalar_slots": sum(SLOT_LIMITS[e] - len(program[t].get(e, ())) for t, e in free_slots),
            }
        )
    for (t, engine), uses in by_slot.items():
        model.add(sum(uses) <= SLOT_LIMITS[engine] - len(program[t].get(engine, ())))
    model.maximize(sum(choices))
    for choice in choices:
        model.add_hint(choice, 0)
    for choice, *_ in placements:
        model.add_hint(choice, 0)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = deterministic_time
    status = solver.solve(model)
    used = solver.response_proto.deterministic_time
    name = solver.status_name(status)
    report = {
        "status": name,
        "literal_broadcasts": len(literals),
        "site_windows": site_windows,
        "deterministic_budget": deterministic_time,
        "deterministic_time": used,
        "stop": budget_stop(name, used, deterministic_time, solver.wall_time, math.inf),
    }
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        if status == cp_model.UNKNOWN:
            return None, report
        raise RuntimeError(f"constant-lane model lost its unchanged feasible input: {name}")
    output = deepcopy(kernel)
    bundles = output["instrs"]
    removed = sorted((s["pc"], s["slot"]) for s, v in zip(literals, choices, strict=True) if solver.value(v))
    for t, i in reversed(removed):
        del bundles[t]["valu"][i]
    additions = {"load": 0, "flow": 0}
    for v, t, engine, word, value in placements:
        if solver.value(v):
            slot = ["const", word, value] if engine == "load" else ["add_imm", word, zero, value]
            bundles[t].setdefault(engine, []).append(slot)
            additions[engine] += 1
    report.update(
        removed=removed,
        scalar_slots=additions,
        arithmetic_lanes_saved=VLEN * len(removed),
        upper_bound=solver.best_objective_bound,
    )
    return output, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--deterministic-time", type=float, default=2.0)
    args = parser.parse_args()
    result, report = materialize(json.loads(args.kernel.read_text()), args.deterministic_time)
    print(json.dumps(report))
    if result is None:
        return 1
    args.out.write_text(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
