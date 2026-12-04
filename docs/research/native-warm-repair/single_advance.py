"""Measure cannot-advance reasons around the original fixed startup clocks."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb

from repair import enabled, hint_values, read_model, signed_precedences, task_list, verify_assignment


def study(raw):
    source = pb.CpModelProto.FromString(raw)
    numbers = {v.name: i for i, v in enumerate(source.variables)}
    assignment = hint_values(source)
    verify_assignment(source, assignment)
    _, _, ordinary, guarded = signed_precedences(source)
    count = len(assignment)
    active = [
        i
        for engine, i, guard in task_list(source)
        if engine == "cumul_valu" and (guard is None or enabled([guard], assignment))
    ]
    occupied = Counter(assignment[i] for i in active)
    candidates = 0
    early = []
    for clock in active:
        tick = assignment[clock]
        name = source.variables[clock].name
        if not 7 <= tick <= 80 or not name.startswith("c") or not name[1:].isdigit():
            continue
        op = int(name[1:])
        clocks = {clock}
        if f"shift_{op}" in numbers:
            # Keep the common synthetic clocks free along with the choice's
            # issue clock. They cannot independently certify a release here.
            clocks.update(numbers[f"alu_c{op}_{i}"] for i in range(8))
            clocks.update(
                numbers[f"{role}_{name if role == 'completion' else op}"]
                for role in ("completion", "shifted_dest_start")
            )
        candidates += 1
        release = source.variables[clock].domain[0]
        terms = set(ordinary.get(clock, ()))
        for literal, arcs in guarded.get(clock, {}).items():
            if enabled([literal], assignment):
                terms.update(arcs)
        for item, lag in terms:
            if item < count and item not in clocks:
                release = max(release, assignment[item] + lag)
        if release < 7:
            early.append(
                {
                    "clock": name,
                    "original_tick": tick,
                    "proved_earliest": release,
                    "early_dates_with_room": [t for t in range(max(0, release), 7) if occupied[t] < 6],
                }
            )
    return {
        "source_sha256": sha256(raw).hexdigest(),
        "active_vector_issues_considered": candidates,
        "candidates_with_early_ready_window": early,
        "scope": "single issue group, other original clocks and all modes fixed",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(read_model(args.source)), indent=2))


if __name__ == "__main__":
    main()
