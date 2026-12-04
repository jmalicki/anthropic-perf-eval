"""The native select-lag implications preserve the proven 54 assignment."""

import gzip
import importlib.util
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "docs/research/cpsat-lab-three-round"
spec = importlib.util.spec_from_file_location("ternary", DIR / "ternary.py")
ternary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ternary)


def test_native_optimal_assignment_and_model_prefix_are_preserved():
    raw = gzip.decompress((DIR / "native-model.pb.gz").read_bytes())
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    original = [row.SerializeToString(deterministic=True) for row in proto.constraints]
    values = json.loads(gzip.decompress((DIR / "native-54.solution.json.gz").read_bytes()))
    assert len(values) == len(proto.variables)
    assert values[next(i for i, v in enumerate(proto.variables) if v.name == "makespan")] == 54
    stats = ternary.add_mode_precedences(proto)
    assert stats == {"source_unguarded": 40, "source_guarded": 4, "added": 88}
    assert original == [row.SerializeToString(deterministic=True) for row in proto.constraints[: len(original)]]
    for constraint in proto.constraints[len(original) :]:
        active = all(
            values[literal if literal >= 0 else ~literal] == int(literal >= 0)
            for literal in constraint.enforcement_literal
        )
        if active:
            row = constraint.linear
            total = sum(values[v] * k for v, k in zip(row.vars, row.coeffs, strict=True))
            assert row.domain[0] <= total <= row.domain[-1]


def test_derived_rows_preserve_all_small_guarded_assignments():
    proto = cp_model_pb2.CpModelProto()
    for name, domain in [("src", [0, 3]), ("dst", [0, 5]), ("select_choice_0", [0, 1]), ("guard", [0, 1])]:
        proto.variables.add(name=name, domain=domain)
    row = proto.constraints.add(name="mode_precedence", enforcement_literal=[3]).linear
    row.vars.extend([1, 0, 2])
    row.coeffs.extend([1, -1, -1])
    row.domain.extend([1, (1 << 63) - 1])
    ternary.add_mode_precedences(proto)
    for src in range(4):
        for dst in range(6):
            for mode in (0, 1):
                for guard in (0, 1):
                    values = [src, dst, mode, guard]
                    feasible = not guard or dst - src - mode >= 1
                    if not feasible:
                        continue
                    for c in proto.constraints[1:]:
                        active = all(values[l if l >= 0 else ~l] == int(l >= 0) for l in c.enforcement_literal)
                        if active:
                            assert (
                                sum(values[v] * k for v, k in zip(c.linear.vars, c.linear.coeffs)) >= c.linear.domain[0]
                            )
