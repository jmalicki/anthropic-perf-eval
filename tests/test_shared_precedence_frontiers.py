from itertools import product

from ortools.sat import cp_model_pb2 as pb
import pytest

from scripts.research.shared_precedence_frontiers import share_frontiers

LOW = -(2**63)
HIGH = 2**63 - 1


def graph():
    model = pb.CpModelProto()
    for name in ("x", "y", "a", "b", "c", "guard"):
        model.variables.add(name=name, domain=(0, 1) if name == "guard" else (0, 2))
    for src in (0, 1):
        for dst, lag in ((2, -1), (3, 0), (4, 1)):
            lin = model.constraints.add().linear
            # Opposite signs and direction encode the same lower-bound relation.
            lin.vars.extend((src, dst))
            lin.coeffs.extend((1, -1) if src else (-1, 1))
            lin.domain.extend((LOW, -lag) if src else (lag, HIGH))
    guard = model.constraints.add(name="guarded", enforcement_literal=(5,))
    guard.linear.vars.extend((2, 0))
    guard.linear.coeffs.extend((1, -1))
    guard.linear.domain.extend((1, HIGH))
    interval_idx = len(model.constraints)
    iv = model.constraints.add(name="unit").interval
    iv.start.vars.append(2)
    iv.start.coeffs.append(1)
    iv.end.CopyFrom(iv.start)
    iv.end.offset = iv.size.offset = 1
    model.constraints.add().no_overlap.intervals.append(interval_idx)
    model.solution_hint.vars.extend((0, 1))
    model.solution_hint.values.extend((1, 0))
    model.objective.vars.append(4)
    model.objective.coeffs.append(1)
    return model


def accepts(model, values):
    def value(expr):
        return expr.offset + sum(c * values[i] for i, c in zip(expr.vars, expr.coeffs, strict=True))

    for row in model.constraints:
        if row.enforcement_literal and not values[row.enforcement_literal[0]]:
            continue
        if row.HasField("linear"):
            lin = row.linear
            if (
                not lin.domain[0]
                <= sum(c * values[i] for i, c in zip(lin.vars, lin.coeffs, strict=True))
                <= lin.domain[-1]
            ):
                return False
        if row.HasField("lin_max"):
            rel = row.lin_max
            if value(rel.target) != max(value(e) for e in rel.exprs):
                return False
    return True


@pytest.mark.parametrize("exact", [False, True])
def test_factor_preserves_all_original_assignments(exact):
    original = graph()
    model = graph()
    assert share_frontiers(model, 1, exact) == {
        "frontiers": 1,
        "removed": 6,
        "added": 4 if exact else 5,
        "net_saved": 2 if exact else 1,
    }
    assert model.variables[:-1] == original.variables
    assert list(model.variables[-1].domain) == [0, 2]
    assert model.objective == original.objective
    assert list(model.solution_hint.values) == [1, 0, 1]
    no_overlap = next(r.no_overlap for r in model.constraints if r.HasField("no_overlap"))
    assert model.constraints[no_overlap.intervals[0]].name == "unit"
    for times in product(range(3), repeat=5):
        for guard in (0, 1):
            values = (*times, guard)
            extensions = [t for t in range(3) if accepts(model, (*values, t))]
            assert bool(extensions) == accepts(original, values)
            if extensions:
                assert extensions[0] == max(times[:2])
                if exact:
                    assert len(extensions) == 1


def test_missing_edge_does_not_complete_a_rectangle():
    model = graph()
    model.constraints[0].enforcement_literal.append(5)
    original = model.SerializeToString()
    assert share_frontiers(model, 1)["frontiers"] == 0
    assert model.SerializeToString() == original


def test_incomplete_hint():
    model = graph()
    del model.solution_hint.vars[0]
    del model.solution_hint.values[0]
    share_frontiers(model, 1)
    assert list(model.solution_hint.vars) == [1]


def test_cli_rejects_a_frontier_that_exceeds_the_model_domain_limit(tmp_path):
    import subprocess
    import sys

    original = graph()
    for v in original.variables[:5]:
        v.domain[:] = [0, 1_700_000_000_000_000_000]
    original.ClearField("objective")
    # Avoid adding other potentially overflowing arithmetic unrelated to the sum.
    for row in original.constraints:
        if row.HasField("linear"):
            if row.linear.domain[0] == LOW:
                row.linear.domain[1] = 0
            else:
                row.linear.domain[0] = 0
    source = tmp_path / "source.pb"
    out = tmp_path / "modified.pb"
    data = original.SerializeToString()
    source.write_bytes(data)
    cmd = [sys.executable, "-m", "scripts.research.shared_precedence_frontiers", str(source)]
    control = subprocess.run([*cmd, "--out", str(tmp_path / "unchanged.pb")], capture_output=True, text=True)
    assert control.returncode == 0, control.stderr
    failed = subprocess.run([*cmd, "--out", str(out), "--minimum-saving", "1"], capture_output=True, text=True)
    assert failed.returncode and "domain" in failed.stderr.lower(), failed.stderr
    assert not out.exists()
    assert source.read_bytes() == data
