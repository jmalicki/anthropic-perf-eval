"""Verify and count native M883 donors archived directly or as single-shift recipes."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from scripts.research.cpsat_schedule_crossover import enabled, hint_values, verify_assignment


SOURCE_SHA256 = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
DONOR_SHA256 = "176c2acc802369222a73c66c611b72a63f19e958bee7281c74bb723811093e47"
WEIGHTS = {"cumul_alu": 1, "cumul_valu": 8}


def read_checked(path, digest):
    raw = gzip.decompress(path.read_bytes())
    if sha256(raw).hexdigest() != digest:
        raise ValueError(f"archive digest mismatch for {path}")
    return raw


def census(source_path, donor_path):
    source = cp_model_pb2.CpModelProto.FromString(read_checked(source_path, SOURCE_SHA256))
    base = hint_values(source)
    index = {var.name: i for i, var in enumerate(source.variables)}
    donor = json.loads(read_checked(donor_path, DONOR_SHA256))
    candidates = {"hint": base, "shift_878": donor}
    # Tick-8 variants follow native-middle-shifts/study.py. The tick-880
    # variant follows native-warm-repair/late_shift.py.
    for op, tick in [(879, 8), (943, 8), (944, 8), (1038, 8), (11929, 880)]:
        state = base.copy()
        if base[index[f"c{op}"]] != tick or base[index[f"shift_{op}"]]:
            raise ValueError(f"unexpected baseline for operation {op}")
        state[index[f"shift_{op}"]] = 1
        for lane in range(8):
            state[index[f"alu_c{op}_{lane}"]] = tick
        if tick == 8:
            state[index[f"shifted_dest_start_{op}"]] = tick
        state[index[f"completion_c{op}"]] = tick
        state[index["total_shifted_ops"]] += 1
        candidates[f"shift_{op}"] = state

    tasks, charges = [], Counter()
    for engine in source.constraints:
        if engine.name not in WEIGHTS:
            continue
        for i in engine.cumulative.intervals:
            row = source.constraints[i]
            (clock,) = row.interval.start.vars
            guard = row.enforcement_literal[0] if row.enforcement_literal else None
            tasks.append((engine.name, clock, guard))
            if guard is not None:
                charges[guard] += WEIGHTS[engine.name]

    results = {}
    for name, state in candidates.items():
        verify_assignment(source, state)
        if state[index["makespan"]] != 883:
            raise ValueError(f"expected M883 for {name}")
        counts, core = Counter(), Counter()
        for engine, clock, guard in tasks:
            if guard is None or enabled([guard], state):
                counts[engine, state[clock]] += 1
                if guard is None or charges[guard] == charges[~guard]:
                    core[engine, state[clock]] += 1

        prefix = {}
        for width in range(1, 15):
            actual_alu, actual_valu = (sum(counts[e, t] for t in range(width)) for e in WEIGHTS)
            core_alu, core_valu = (sum(core[e, t] for t in range(width)) for e in WEIGHTS)
            prefix[width] = dict(
                actual_alu=actual_alu,
                actual_valu=actual_valu,
                core_alu=core_alu,
                core_valu=core_valu,
                core_lanes=core_alu + 8 * core_valu,
            )
        digest = sha256(json.dumps(state, separators=(",", ":")).encode()).hexdigest()
        results[name] = {
            "assignment_sha256": digest,
            "makespan": state[index["makespan"]],
            "shifts": state[index["total_shifted_ops"]],
            "prefix": prefix,
            "drain": {e: sum(counts[e, t] for t in range(880, 883)) for e in WEIGHTS},
        }
    if len({result["assignment_sha256"] for result in results.values()}) != len(candidates):
        raise ValueError("duplicate candidate assignment")
    return {"source_sha256": SOURCE_SHA256, "archived_donor_sha256": DONOR_SHA256, "assignments": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("donor", type=Path)
    args = parser.parse_args()
    print(json.dumps(census(args.source, args.donor), indent=2))
