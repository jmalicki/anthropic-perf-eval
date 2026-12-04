"""Check bucket rows on the native compiler's independently replayed witness."""

import gzip
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from scripts.research.coarse_issue_buckets import add_buckets


def test_native_witness_extends_to_all_bucket_rows():
    fixture = Path(__file__).resolve().parents[1] / "docs/research/cpsat-lab-reduced"
    proto = cp_model_pb2.CpModelProto.FromString(gzip.decompress((fixture / "native-model.pb.gz").read_bytes()))
    assignment = json.loads(gzip.decompress((fixture / "native-97.solution.json.gz").read_bytes()))
    old_vars, old_rows = len(proto.variables), len(proto.constraints)
    stats = add_buckets(proto, 8, 96)
    assert stats["skipped_cumulatives"] == 1
    assignment.extend([0] * (len(proto.variables) - old_vars))
    pending = []
    for constraint in list(proto.constraints)[old_rows:]:
        linear = constraint.linear
        if constraint.enforcement_literal:
            assert len(constraint.enforcement_literal) == 1
            literal = constraint.enforcement_literal[0]
            assert literal >= old_vars
            value = assignment[linear.vars[0]]
            pending.append((literal, linear.domain[0] <= value <= linear.domain[-1]))
        elif pending:
            # Exactly-one row includes the interval's optional presence, when any.
            literals = [idx for idx, _ in pending]
            assert list(linear.vars[: len(literals)]) == literals
            remainder = sum(
                assignment[v] * c for v, c in zip(linear.vars[len(literals) :], linear.coeffs[len(literals) :])
            )
            required = linear.domain[0] - remainder
            if required:
                eligible = [idx for idx, fits in pending if fits]
                assert required == 1 and len(eligible) == 1
                assignment[eligible[0]] = 1
            pending = []
        if not constraint.enforcement_literal or assignment[constraint.enforcement_literal[0]]:
            value = sum(assignment[v] * c for v, c in zip(linear.vars, linear.coeffs))
            assert any(lo <= value <= hi for lo, hi in zip(linear.domain[::2], linear.domain[1::2]))
    assert not pending


def test_all_small_assignments_include_optional_and_overflow_cases():
    proto = cp_model_pb2.CpModelProto()
    for name, domain in [("a", [0, 6]), ("b", [0, 6]), ("present", [0, 1])]:
        proto.variables.add(name=name, domain=domain)
    for var, guard in [(0, None), (1, -3)]:  # b is present when the Boolean is false
        row = proto.constraints.add()
        if guard is not None:
            row.enforcement_literal.append(guard)
        row.interval.start.vars.append(var)
        row.interval.start.coeffs.append(1)
        row.interval.size.offset = 1
        row.interval.end.vars.append(var)
        row.interval.end.coeffs.append(1)
        row.interval.end.offset = 1
    resource = proto.constraints.add().cumulative
    resource.intervals.extend([0, 1])
    resource.demands.add(offset=1)
    resource.demands.add(offset=1)
    resource.capacity.offset = 1
    old_rows, old_vars = len(proto.constraints), len(proto.variables)
    add_buckets(proto, 2, 4)
    for a in range(7):
        for b in range(7):
            for present in range(2):
                values = [a, b, present] + [0] * (len(proto.variables) - old_vars)
                pending = []
                valid = True
                for row in list(proto.constraints)[old_rows:]:
                    z = row.linear
                    if row.enforcement_literal:
                        idx = row.enforcement_literal[0]
                        pending.append((idx, z.domain[0] <= values[z.vars[0]] <= z.domain[-1]))
                        continue
                    if pending:
                        remainder = sum(values[v] * c for v, c in zip(z.vars[len(pending) :], z.coeffs[len(pending) :]))
                        if z.domain[0] - remainder:
                            matches = [v for v, fits in pending if fits]
                            assert len(matches) == 1
                            values[matches[0]] = 1
                        pending = []
                    total = sum(values[v] * c for v, c in zip(z.vars, z.coeffs))
                    valid &= z.domain[0] <= total <= z.domain[-1]
                # Coarse buckets are redundant, not a replacement for the
                # original cumulative: collisions are caught by that row.
                assert valid or (not present and a // 2 == b // 2 and a < 4 and b < 4)
                if present or a != b:
                    assert valid
