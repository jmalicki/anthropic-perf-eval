"""Find and replay independently timed middle shifts in a native 883 assignment."""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2 as pb

NATIVE = Path(__file__).resolve().parent.parent / "native-proof-strength"
sys.path.insert(0, str(NATIVE))
from endpoint import read_model, signed_precedences  # noqa: E402
from prefix import CAPACITY, task_list  # noqa: E402
from scripts.research.cpsat_schedule_crossover import enabled, interval_data, verify_assignment  # noqa: E402

SOURCE_DIGEST = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
BEGIN, STOP = 7, 880


def values_from_hint(model):
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    return [hint.get(i, v.domain[0] if v.domain[0] == v.domain[-1] else None) for i, v in enumerate(model.variables)]


def statistics(model, values):
    intervals = interval_data(model, values)
    counts, tail = {}, {}
    for row in model.constraints:
        if row.name not in CAPACITY:
            continue
        starts = [intervals[i][0] for i in row.cumulative.intervals if i in intervals]
        counts[row.name] = [sum(t < width for t in starts) for width in (7, 14)]
        tail[row.name] = [
            [i, intervals[i][0]] for i in row.cumulative.intervals if i in intervals and intervals[i][0] >= STOP
        ]
    return {
        "w7": {k: v[0] for k, v in counts.items()},
        "w14": {k: v[1] for k, v in counts.items()},
        "w7_arithmetic": counts["cumul_alu"][0] + 8 * counts["cumul_valu"][0],
        "w14_arithmetic": counts["cumul_alu"][1] + 8 * counts["cumul_valu"][1],
        "tail_valu": tail["cumul_valu"],
        "tail_alu": tail["cumul_alu"],
    }


def match(windows, spare):
    """Earliest-deadline matching for unit slots in inclusive intervals."""
    remaining = dict(spare)
    result = {}
    for lane, (lo, hi) in sorted(windows.items(), key=lambda item: item[1][1]):
        tick = next((t for t in sorted(remaining) if lo <= t <= hi and remaining[t]), None)
        if tick is None:
            return None
        result[lane] = tick
        remaining[tick] -= 1
    return result


def study(raw):
    digest = sha256(raw).hexdigest()
    if digest != SOURCE_DIGEST:
        raise ValueError("unexpected native control model")
    source = pb.CpModelProto.FromString(raw)
    base = values_from_hint(source)
    verify_assignment(source, base)
    n = len(base)
    names = {v.name: i for i, v in enumerate(source.variables) if v.name}
    _, _, ordinary, guarded = signed_precedences(source)
    tasks = task_list(source)
    alu = Counter(base[c] for e, c, g in tasks if e == "cumul_alu" and (g is None or enabled([g], base)))
    spare = {t: 12 - alu[t] for t in range(BEGIN, STOP) if alu[t] < 12}

    def signed_value(i):
        return base[i] if i < n else -base[i - n]

    def lower(index, changed, local):
        terms = set(ordinary.get(index, ()))
        for guard, preds in guarded.get(index, {}).items():
            if enabled([guard], local):
                terms.update(preds)
        return max(
            (signed_value(j) + k for j, k in terms if j % n not in changed),
            default=-(1 << 31),
        )

    choices = {}
    for name, shift in names.items():
        if not name.startswith("shift_") or base[shift] != 0:
            continue
        op = int(name.removeprefix("shift_"))
        clock = names[f"c{op}"]
        if BEGIN <= base[clock] < STOP:
            choices[op] = (
                shift,
                clock,
                names[f"shifted_dest_start_{op}"],
                names[f"completion_c{op}"],
                [names[f"alu_c{op}_{i}"] for i in range(8)],
            )

    def bundle_windows(ops):
        state = base.copy()
        changed = set()
        for op in ops:
            shift, _, first, completion, lanes = choices[op]
            state[shift] = 1
            changed.update([first, completion, *lanes])
        windows = {}
        for op in ops:
            _, _, _, completion, lanes = choices[op]
            latest = -lower(n + completion, changed, state)
            windows.update(
                {
                    lane: (
                        max(BEGIN, source.variables[lane].domain[0], lower(lane, changed, state)),
                        min(STOP - 1, source.variables[lane].domain[-1], latest, -lower(n + lane, changed, state)),
                    )
                    for lane in lanes
                }
            )
        return windows

    groups = {}
    candidate_window_counts = Counter()
    for op in choices:
        windows = bundle_windows((op,))
        candidate_window_counts[sum(any(lo <= t <= hi for t in spare) for lo, hi in windows.values())] += 1
        if match(windows, spare) is not None:
            groups[op] = windows

    # The original liveness size equality can require an auxiliary update
    # when a representation's first write or completion changes.
    scratch = []
    for row in source.constraints:
        if not row.name.startswith("scratch_live_size_") or not row.HasField("linear"):
            continue
        terms = dict(zip(row.linear.vars, row.linear.coeffs, strict=True))
        sizes = [i for i in terms if source.variables[i].name.startswith("live_size_")]
        if len(sizes) == 1 and terms[sizes[0]] == 1 and row.linear.domain[0] == row.linear.domain[-1]:
            scratch.append((sizes[0], terms, row.linear.domain[0]))

    def make(ops, slot_match):
        state = base.copy()
        for op in ops:
            shift, clock, first, completion, lanes = choices[op]
            clock_values = [slot_match[i] for i in lanes]
            state[shift] = 1
            for lane, value in zip(lanes, clock_values, strict=True):
                state[lane] = value
            state[first] = min(clock_values)
            state[completion] = max(base[clock], max(clock_values))
        for size, terms, rhs in scratch:
            if any(state[i] != base[i] for i in terms):
                state[size] = rhs - sum(k * state[i] for i, k in terms.items() if i != size)
        state[names["total_shifted_ops"]] += len(ops)
        verify_assignment(source, state)
        return state

    retained = {}
    rejected = {}
    combination_capacity = []
    single_replays = []
    baseline = statistics(source, base)
    for size in range(1, min(len(groups), sum(spare.values()) // 8) + 1):
        for ops in combinations(sorted(groups), size):
            windows = bundle_windows(ops)
            if size > 1:
                eligible = {t for t in spare if any(lo <= t <= hi for lo, hi in windows.values())}
                combination_capacity.append(
                    {
                        "ops": ops,
                        "usable_ticks": sorted(eligible),
                        "available_slots": sum(spare[t] for t in eligible),
                        "required_slots": len(windows),
                    }
                )
            matching = match(windows, spare)
            if matching is None:
                continue
            try:
                candidate = make(ops, matching)
            except ValueError as error:
                rejected[str(ops)] = str(error)
                continue
            counts = statistics(source, candidate)
            if counts["tail_valu"] != baseline["tail_valu"] or counts["tail_alu"] != baseline["tail_alu"]:
                raise ValueError("source replay changed the actual drain calendar")
            if size == 1:
                single_replays.append(ops[0])
            retained.setdefault(
                base[names["total_shifted_ops"]] + size,
                (
                    candidate,
                    {
                        "ops": ops,
                        "lane_dates": {source.variables[i].name: t for i, t in sorted(matching.items())},
                        "statistics": counts,
                        "assignment_sha256": sha256(json.dumps(candidate, separators=(",", ":")).encode()).hexdigest(),
                    },
                ),
            )
    report = {
        "source_sha256": digest,
        "makespan": base[names["makespan"]],
        "original_shifts": base[names["total_shifted_ops"]],
        "original_statistics": baseline,
        "allowed_scalar_ticks": [BEGIN, STOP],
        "original_free_alu_slots": spare,
        "considered_ops": len(choices),
        "individual_matchable_ops": {
            op: {
                "original_valu_date": base[choices[op][1]],
                "lane_slot_choices": {
                    source.variables[i].name: [t for t in spare if lo <= t <= hi] for i, (lo, hi) in windows.items()
                },
            }
            for op, windows in sorted(groups.items())
        },
        "window_eligible_lane_counts": dict(candidate_window_counts),
        "source_verified_single_ops": single_replays,
        "simultaneous_candidates": combination_capacity,
        "replay_rejections": rejected,
        "witnesses": {s: record for s, (_, record) in retained.items()},
    }
    return report, retained


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--write-highest", type=Path)
    args = parser.parse_args()
    report, retained = study(read_model(args.source))
    if args.write_highest is not None and retained:
        with args.write_highest.open("x") as stream:
            json.dump(retained[max(retained)][0], stream, separators=(",", ":"))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
