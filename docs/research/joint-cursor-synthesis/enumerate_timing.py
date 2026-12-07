"""Enumerate scheduling-equivalent 48-word layouts in the late-rank families."""

import argparse
from collections import Counter
from dataclasses import asdict
import hashlib
from itertools import product
import json
from pathlib import Path

from scripts.kernel_lift import check_schedule, condense
from scripts.research.fixed_instruction_control import check_identity
from scripts.research.retiming_windows import mandatory_window_floor
from scripts.reschedule_kernel import cpsat, emit, greedy
from solve import V, Layout, Lower, assert_layout, replay
from timing import startup_floor, window_bound

CAPACITY = 48
PITCHES = (*range(-8, -2), *range(3, 9))


def affine(n, width):
    for pitch, base in product(PITCHES, range(CAPACITY - V + 1)):
        starts = tuple(base + row * pitch for row in range(n))
        if abs(pitch) >= width and min(starts) >= 0 and max(starts) <= CAPACITY - V:
            mask = sum(((1 << width) - 1) << start for start in starts)
            yield starts, pitch, mask


def siblings():
    for pitch in PITCHES:
        pairs = [group for group in affine(2, 3) if group[1] == pitch]
        for (first, _, a), (second, _, b) in product(pairs, repeat=2):
            if not a & b:
                yield (*first, *second), pitch, a | b


def layouts(first):
    initial = list(affine(2, 4 if first == "anchor" else 3))
    middle = list(siblings() if first == "anchor" else affine(4, 3))
    last = list(affine(8, 3))
    for (c, pc, cm), (b, pb, bm) in product(last, middle):
        if cm & bm:
            continue
        for a, pa, am in initial:
            if (cm | bm) & am:
                continue
            live = cm | bm | am
            blocks = [i for i in range(CAPACITY // V) if live & (((1 << V) - 1) << (V * i))]
            result = Layout(
                CAPACITY, [list(a), list(b), list(c)], [first, "rank"], [pa, pb, pc], [[0, pb], [0, 0]], blocks
            )
            assert_layout(result)
            yield result


def signature(layout):
    """Keep paid copies from each raw capture, anchor copies, and consumer stages per block."""
    data = [[0] * 8 for _ in range(CAPACITY // V)]
    word = 0
    for depth, rows in enumerate(layout.starts):
        for start in rows:
            for field in range(3):
                data[(start + field) // V][word // V] += 1
                word += 1
            if depth == 0 and layout.modes[0] == "anchor":
                data[(start + 3) // V][6] += 1
            for b in range(start // V, (start + V - 1) // V + 1):
                data[b][7] |= 1 << depth
    return tuple(sorted(tuple(block) for b, block in enumerate(data) if b in layout.blocks))


def representatives(first):
    exemplars = {}
    placements = 0
    for layout in layouts(first):
        placements += 1
        exemplars.setdefault(signature(layout), layout)
    return placements, list(exemplars.values())


def lift_with_bound(layout, horizon):
    lower = Lower()
    graph = lower.lower(layout)
    releases = {op: startup_floor(tuple(layout.modes), level) for op, level in lower.query_reads.items()}
    bound, head, tail = window_bound(graph, graph.edges, {}, releases)
    windows = mandatory_window_floor(
        graph,
        condense(graph),
        head,
        [t + 1 for t in tail],
        set(),
        set(),
        lower=bound["bound"],
        horizon=horizon,
        propagate=True,
    )
    return lower, graph, windows["bound"] if windows is not None else bound["bound"]


def certify():
    result = {}
    for first in ("rank", "anchor"):
        placements, exemplars = representatives(first)
        bounds = Counter()
        weakest = None
        for layout in exemplars:
            _, _, certified = lift_with_bound(layout, 34)
            bounds[certified] += 1
            if weakest is None or certified < weakest["lower"]:
                weakest = {"layout": asdict(layout), "lower": certified}
        result[first] = {
            "layouts": placements,
            "scheduling_signatures": len(exemplars),
            "lower_bound_histogram": dict(sorted(bounds.items())),
            "first_minimum_bound_layout": weakest,
        }
    return result


def search(horizon, budget, output, refine=0):
    output.mkdir(parents=True, exist_ok=True)
    result = {
        "horizon": horizon,
        "budget_per_signature": budget,
        "refinement_budget": refine,
        "seed": 0,
        "workers": 1,
        "families": {},
    }
    for first in ("rank", "anchor"):
        placements, exemplars = representatives(first)
        candidates = []
        for ordinal, layout in enumerate(exemplars):
            lower, graph, floor = lift_with_bound(layout, horizon)
            if floor <= horizon:
                hint = greedy(graph)
                candidates.append((max(hint) + 1, floor, ordinal, layout, graph, hint, lower.code))
        cases = []
        for h, floor, ordinal, layout, graph, hint, original in sorted(candidates, key=lambda row: row[:2]):
            dates, shifted, info = cpsat(
                graph,
                hint,
                budget,
                180,
                workers=1,
                seed=0,
                valu_shift=False,
                log=False,
                target_horizon=horizon,
                use_hint=True,
                use_mandatory_window_floor=True,
                propagate_mandatory_windows=True,
            )
            first_attempt = {}
            if info["status"] == "UNKNOWN" and refine:
                first_attempt = {
                    "status": info["status"],
                    "deterministic_time": info["deterministic_time"],
                    "stop": info["stop"],
                }
                dates, shifted, info = cpsat(
                    graph,
                    hint,
                    refine,
                    180,
                    workers=1,
                    seed=0,
                    valu_shift=False,
                    log=False,
                    target_horizon=horizon,
                    use_hint=False,
                    use_mandatory_window_floor=True,
                    propagate_mandatory_windows=True,
                    use_window_escape=True,
                )
            case = {
                "signature_ordinal": ordinal,
                "status": info["status"],
                "deterministic_time": info["deterministic_time"],
                "stop": info["stop"],
                "solver_bound": info["bound"],
                "greedy": h,
                "window_bound": floor,
            }
            if first_attempt:
                case["first_attempt"] = first_attempt
            cases.append(case)
            if dates is not None:
                assert not shifted and not check_schedule(graph, dates)
                code = emit(graph, dates)
                check_identity(original, code)
                data = (json.dumps(code, sort_keys=True, separators=(",", ":")) + "\n").encode()
                (output / f"{first}.json").write_bytes(data)
                case.update(
                    layout=asdict(layout), physical=replay(layout, code), tape_sha256=hashlib.sha256(data).hexdigest()
                )
                break
        result["families"][first] = {
            "layouts": placements,
            "signatures": len(exemplars),
            "signatures_within_horizon": len(candidates),
            "searched": cases,
        }
        (output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--horizon", type=int, default=33)
    parser.add_argument("--budget", type=float, default=0.8)
    parser.add_argument("--refine-budget", type=float, default=0)
    args = parser.parse_args()
    if args.horizon < 1 or args.budget <= 0 or args.refine_budget < 0:
        parser.error("horizon and deterministic budget must be positive")
    result = certify() if args.output is None else search(args.horizon, args.budget, args.output, args.refine_budget)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
