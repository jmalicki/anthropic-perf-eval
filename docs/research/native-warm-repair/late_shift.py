"""Replay a source-feasible extra scalarized issue in the native 883 tail."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2 as pb

from repair import hint_values, interval_data, prefix_counts, read_model, verify_assignment


def study(raw):
    source = pb.CpModelProto.FromString(raw)
    values = hint_values(source)
    verify_assignment(source, values)
    indices = {v.name: i for i, v in enumerate(source.variables)}
    op = 11929
    t = values[indices[f"c{op}"]]
    if t != 880 or values[indices[f"shift_{op}"]] != 0:
        raise ValueError("unexpected candidate or original date")
    alternate = values.copy()
    alternate[indices[f"shift_{op}"]] = 1
    for lane in range(8):
        alternate[indices[f"alu_c{op}_{lane}"]] = t
    alternate[indices[f"completion_c{op}"]] = t
    alternate[indices["total_shifted_ops"]] += 1
    verify_assignment(source, alternate)
    result = {}
    for name, state in (("original", values), ("shifted", alternate)):
        exact = interval_data(source, state)
        width7 = prefix_counts(source, state, 7)
        tail = {}
        for r in source.constraints:
            if r.name in ("cumul_valu", "cumul_alu"):
                tail[r.name] = sum(j in exact and exact[j][0] >= 880 for j in r.cumulative.intervals)
        result[name] = {"w7": width7, "tail": tail, "shifts": state[indices["total_shifted_ops"]]}
    return alternate, {
        "source_sha256": sha256(raw).hexdigest(),
        "op_index": op,
        "makespan": alternate[indices["makespan"]],
        "verified_original": True,
        **result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    _, receipt = study(read_model(args.source))
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
