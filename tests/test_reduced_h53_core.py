"""Family deletion yields relaxations and preserves referenced interval indices."""

import gzip
import importlib.util
from pathlib import Path

from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "docs/research/cpsat-lab-three-round-core/experiment.py"
spec = importlib.util.spec_from_file_location("h53_core", SCRIPT)
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def test_family_deletion_preserves_original_model_except_removed_rows():
    raw = gzip.decompress((ROOT / "docs/research/cpsat-lab-three-round/native-model.pb.gz").read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    removed = {"scratch", "shift", "cumul_valu"}
    relaxed, counts = study.model_without(raw, removed)
    assert counts.keys() == removed
    assert source.variables == relaxed.variables
    assert source.objective == relaxed.objective
    assert not relaxed.HasField("solution_hint")
    for original, row in zip(source.constraints, relaxed.constraints, strict=False):
        group = study.family(original)
        if group in removed:
            assert row.WhichOneof("constraint") is None
        else:
            assert original == row
        if original.WhichOneof("constraint") == "interval":
            assert original == row
    assert len(relaxed.constraints) == len(source.constraints) + 1
    cap = relaxed.constraints[-1].linear
    assert cap.domain[-1] == 53
    assert source.variables[cap.vars[0]].name == "makespan"


def test_four_pair_certificate_and_mutated_premises():
    spec = importlib.util.spec_from_file_location(
        "flow_certificate", ROOT / "docs/research/cpsat-lab-three-round-core/certificate.py"
    )
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    raw = gzip.decompress((ROOT / "docs/research/cpsat-lab-three-round/native-model.pb.gz").read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    result = checker.check_model(source)
    assert result["checked_original_rows"] == 113
    assert result["minimum_flow_issues"] > result["flow_slots"]
    # Each change invalidates a premise the checker uses, rather than the model hash.
    for mutation in ("release", "capacity", "precedence", "guard"):
        proto = cp_model_pb2.CpModelProto.FromString(raw)
        if mutation == "release":
            next(v for v in proto.variables if v.name == "c234").domain[0] = 36
        elif mutation == "capacity":
            next(c for c in proto.constraints if c.name == "cumul_flow").cumulative.capacity.offset = 2
        elif mutation == "precedence":
            next(c for c in proto.constraints if c.name == "select_prec_236_dep_234_opt").linear.domain[0] = 0
        else:
            flow = next(c for c in proto.constraints if c.name == "cumul_flow").cumulative
            target = next(i for i, v in enumerate(proto.variables) if v.name == "c234")
            index = next(i for i in flow.intervals if list(proto.constraints[i].interval.start.vars) == [target])
            del proto.constraints[index].enforcement_literal[:]
        try:
            checker.check_model(proto)
        except ValueError:
            pass
        else:
            raise AssertionError(f"failed to reject mutated {mutation} premise")


def test_certified_workload_inequalities_imply_54():
    from itertools import product

    for makespan in range(37, 54):
        for modes in product((0, 1), repeat=8):
            pair_bounds = all(makespan - modes[2 * i] - modes[2 * i + 1] >= 52 for i in range(4))
            capacity_bound = makespan + sum(modes) >= 58
            assert not (pair_bounds and capacity_bound)
