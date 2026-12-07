"""Exhaustively check that case closure preserves the original source solutions."""

from itertools import product
import json

from cpsat_lab._model import snapshot
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_service import specialize
from floor import derive
from joint_flow import replay


def check():
    try:
        derive(b"", 3, 2, width=2, drain=2)
    except ValueError as exc:
        if "disjoint" not in str(exc):
            raise
    else:
        raise ValueError("overlapping endpoint windows would double-count capacity")
    model = cp_model.CpModel()
    pack, direct, fma, helper = [model.new_bool_var(n) for n in ("pack", "direct", "fma", "helper")]
    load = model.new_int_var(0, 3, "producer")
    subtract = model.new_int_var(0, 3, "subtract")
    model.add_exactly_one(pack, direct, fma).with_name("alt_one_0")
    model.add_implication(pack, helper)
    model.add_implication(fma, helper)
    model.add(helper <= pack + fma)
    model.add(load >= 2).only_enforce_if(helper)
    model.add(subtract >= load + 1).only_enforce_if([fma, helper, fma])
    optional = model.new_optional_fixed_size_interval_var(subtract, 1, fma, "subtraction")
    model.add_cumulative([optional], [1], 6).with_name("cumul_valu")
    raw = snapshot(model)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    counts = []
    for arm in range(3):
        specialized, facts = specialize(raw, arm)
        target = cp_model_pb2.CpModelProto.FromString(specialized)
        unchanged = 0
        for values in product(*([range(2)] * 4), range(4), range(4)):
            expected = values[arm] == 1 and not replay(source, list(values))["violations"]
            actual = not replay(target, list(values))["violations"]
            if expected != actual:
                raise ValueError((arm, values, expected, actual))
            unchanged += expected
        counts.append(facts | {"native_and_specialized_solutions": unchanged})
    return {"vectors_checked_per_arm": 256, "cases": counts}


if __name__ == "__main__":
    print(json.dumps(check(), indent=2))
