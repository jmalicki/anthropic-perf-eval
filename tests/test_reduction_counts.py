"""Exercise stock CP-SAT out of process from the native scheduler."""

from itertools import product
import json
import subprocess
import sys

from ortools.sat import cp_model_pb2
import pytest


def _fixture(starts, signs, cap, forced=()):
    proto = cp_model_pb2.CpModelProto()
    horizon = max(starts) + 1
    proto.variables.add(name="makespan", domain=[1, horizon])
    proto.objective.vars.append(0)
    proto.objective.coeffs.append(1)
    proto.objective.scaling_factor = 1
    for i, (start, positive) in enumerate(zip(starts, signs, strict=True), 1):
        proto.variables.add(name=f"g{i}", domain=[0, 1])
        interval = proto.constraints.add(enforcement_literal=[i if positive else ~i]).interval
        interval.start.offset = start
        interval.end.offset = start + 1
        interval.size.offset = 1
    cumulative = proto.constraints.add().cumulative
    cumulative.capacity.offset = cap
    for i in range(len(starts)):
        cumulative.intervals.append(i)
        cumulative.demands.add(offset=1)
    if forced:
        row = proto.constraints.add().linear
        row.vars.extend(forced)
        row.coeffs.extend([1] * len(forced))
        row.domain.extend([1, 1])
    proto.solution_hint.vars.extend(range(len(starts) + 1))
    proto.solution_hint.values.extend([horizon, *[int(not s) for s in signs]])
    if forced:
        proto.solution_hint.values[forced[0]] = 1
    return proto


def _run(directory, proto, target, check=False, fails=False, refinements=8):
    source = directory / "source.pb"
    source.write_bytes(proto.SerializeToString())
    out = directory / "stage"
    args = [
        sys.executable,
        "-m",
        "scripts.research.reduction_counts",
        source,
        "--target",
        str(target),
        "--out",
        out,
        "--refinements",
        str(refinements),
        "--budget",
        "0.01",
    ]
    result = subprocess.run([*args, *(["--check"] if check else [])], capture_output=True, text=True)
    assert (result.returncode != 0) == fails, result.stderr
    if fails:
        return result.stderr
    return json.loads((out / "receipt.json").read_text())


@pytest.mark.deep
@pytest.mark.parametrize(
    "starts,signs,cap,forced",
    [
        ([0, 0, 1, 3], [True] * 4, 1, ()),
        ([0, 0, 0, 1, 2], [False, False, False, False, True], 2, ()),
        ([0, 0, 2, 3], [True] * 4, 1, (1, 2)),
    ],
)
def test_count_budgets_preserve_all_assignments(tmp_path, starts, signs, cap, forced):
    model = _fixture(starts, signs, cap, forced)
    target = max(starts) + 1
    report = _run(tmp_path, model, target)
    assert _run(tmp_path, model, target, check=True) == report
    candidate = cp_model_pb2.CpModelProto.FromString((tmp_path / "stage/counts.pb").read_bytes())
    rows = candidate.constraints[len(model.constraints) + 1 :]
    assert rows
    for bits in product((0, 1), repeat=len(starts)):
        if forced and sum(bits[i - 1] for i in forced) != 1:
            continue
        if any(sum(t == k and b == s for t, b, s in zip(starts, bits, signs, strict=True)) > cap for k in set(starts)):
            continue
        for row in rows:
            lhs = sum(bits[i - 1] for i in row.linear.vars)
            assert row.linear.domain[0] <= lhs <= row.linear.domain[1]
    if not forced and all(signs):
        endpoint = report["groups"][0]["max"]
        assert endpoint["history"][0]["value"] == 4
        assert endpoint["bound"] == 3
        assert endpoint["history"][-1]["counts"] > endpoint["history"][0]["counts"]
    (tmp_path / "stage/counts.pb").write_bytes(b"")
    assert "replay mismatch" in _run(tmp_path, model, target, check=True, fails=True)


@pytest.mark.deep
def test_count_infeasibility_only_lifts_the_floor(tmp_path):
    # Two required unit jobs cannot both fit in tick zero at capacity one.
    m = _fixture([0, 1], [True, True], 1)
    for i in (1, 2):
        x = len(m.variables)
        m.variables.add(name=f"c{i}", domain=[0, 1])
        m.solution_hint.vars.append(x)
        m.solution_hint.values.append(i - 1)
        m.solution_hint.values[i] = 1
        iv = m.constraints[i - 1].interval
        iv.start.offset = 0
        iv.start.vars.append(x)
        iv.start.coeffs.append(1)
        iv.end.CopyFrom(iv.start)
        iv.end.offset = 1
        m.constraints.add().linear.CopyFrom(
            cp_model_pb2.LinearConstraintProto(vars=[0, x], coeffs=[1, -1], domain=[1, 2])
        )
    m.constraints.add().linear.CopyFrom(cp_model_pb2.LinearConstraintProto(vars=[1, 2], coeffs=[1, 1], domain=[2, 2]))
    report = _run(tmp_path, m, 1)
    assert report["certified_floor"] == 2
    lifted = cp_model_pb2.CpModelProto.FromString((tmp_path / "stage/lifted.pb").read_bytes())
    assert lifted.constraints.pop().linear.domain[0] == 2
    assert lifted == m


@pytest.mark.deep
def test_independently_refined_endpoints_can_cross(tmp_path):
    # Four choices must issue at tick zero under M <= 5. The fifth at tick
    # four keeps both whole-horizon budgets slack. Each choice uses resource A
    # when true or B when false. Either resource fits the original hint.
    m = _fixture(range(5), [True] * 5, 1)
    m.variables[0].domain[-1] = 8
    m.solution_hint.values[0] = 8
    other = m.constraints.add().cumulative
    other.capacity.offset = 1
    for i in range(5):
        if i < 4:
            x = len(m.variables)
            m.variables.add(name=f"clock{i}", domain=[0, 3])
            m.solution_hint.vars.append(x)
            m.solution_hint.values.append(i)
            iv = m.constraints[i].interval
            iv.start.offset = 0
            iv.start.vars.append(x)
            iv.start.coeffs.append(1)
            iv.end.CopyFrom(iv.start)
            iv.end.offset = 1
            m.constraints.add().linear.CopyFrom(
                cp_model_pb2.LinearConstraintProto(vars=[0, x], coeffs=[1, -1], domain=[5, 8])
            )
        other.intervals.append(len(m.constraints))
        other.demands.add(offset=1)
        m.constraints.add(enforcement_literal=[~(i + 1)]).interval.CopyFrom(m.constraints[i].interval)
    report = _run(tmp_path, m, 5, refinements=1)
    (family,) = report["groups"]
    assert (family["min"]["bound"], family["max"]["bound"]) == (3, 2)
    assert report["certified_floor"] == 6
    assert not (tmp_path / "stage/counts.pb").exists()
