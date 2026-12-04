"""Replay a local H882 suffix assignment with just three counted vacancies at tick 878."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from study import WEIGHT, cp_model_pb2, objective_cap, projection, read_model, require, task_list, tighten
from witness import verify

SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
MOVED = ("alu_c11928_0", "alu_c11928_1", "alu_c11989_0", "completion_c11989")


def replay(raw):
    digest = sha256(raw).hexdigest()
    require(digest == SOURCE, "expected the archived native control")
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    original = dict(zip(proto.solution_hint.vars, proto.solution_hint.values, strict=True))
    makespan = objective_cap(proto, 882)
    require(original[makespan] == 883, "expected the source 883-cycle hint")
    names = {v.name: i for i, v in enumerate(proto.variables) if v.name in MOVED}
    require(len(names) == len(MOVED), "missing witness clocks")
    hints = original.copy()
    for name in MOVED:
        i = names[name]
        require(original[i] == 878, f"unexpected hinted clock {name}")
        hints[i] = 879
    _, _, bounds, ordinary, guarded, arms = tighten(proto)
    tasks = task_list(proto)
    charge = Counter()
    for resource, _, guard in tasks:
        if guard is not None:
            charge[guard] += WEIGHT.get(resource, 0)

    results = []
    for label, assignment in (("translated_hint", original), ("replayed_moves", hints)):
        model, values = projection(proto, 882, 5, bounds, ordinary, guarded, arms, tasks, translated=(assignment, 1))
        actual = verify(model, values)
        nearby = {t: Counter() for t in range(877, 882)}
        for resource, clock, guard in tasks:
            if resource not in WEIGHT:
                continue
            if guard is not None and charge[guard] != charge[~guard]:
                continue
            t = assignment[clock] - 1
            if t in nearby and (guard is None or assignment[max(guard, ~guard)] == int(guard >= 0)):
                nearby[t][resource] += 1
        work = {t: sum(WEIGHT[r] * k for r, k in counts.items()) for t, counts in nearby.items()}
        require(sum(work.values()) == actual, "projected objective differs from core arithmetic count")
        results.append(
            {
                "arm": label,
                "ticks": nearby,
                "core_work": work,
                "drain_core": sum(work[t] for t in range(879, 882)),
                "counted_vacancies_at_878": 60 - work[878],
                "counted_vacancies_in_877_879": 120 - work[877] - work[878],
                "checked_rows": len(model.proto.constraints),
            }
        )
    return {"source_sha256": digest, "moved_from_877_to_878": list(MOVED), "arms": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(read_model(args.source)), sort_keys=True))


if __name__ == "__main__":
    main()
