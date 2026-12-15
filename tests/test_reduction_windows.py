"""Unit checks against wire-format models. These tests run without a solver."""

from ortools.sat import cp_model_pb2
import pytest

from scripts.research.reduction_windows import census, derive, discover


def _model():
    proto = cp_model_pb2.CpModelProto()
    for domain in ([0, 1], [0, 1], [1, 1], [1, 1, 3, 3]):
        proto.variables.add(domain=domain)
    return proto


def _issue(proto, guards=(), *, offset=4, coeff=-1):
    interval = proto.constraints.add(enforcement_literal=guards).interval
    interval.size.offset = 1
    for expr, value in ((interval.start, offset), (interval.end, offset + 1)):
        expr.offset = value
        if coeff:
            expr.vars.append(3)
            expr.coeffs.append(coeff)


def _resource(proto, capacity, demands):
    index = len(proto.constraints)
    resource = proto.constraints.add().cumulative
    resource.capacity.offset = capacity
    for member, demand in enumerate(demands):
        resource.intervals.append(member)
        resource.demands.add(offset=demand)
    return index


def _signed():
    proto = _model()
    # 6*x + 2*(1-x) + 4*(1-y) + 1 <= 9. One extra fixed-false interval.
    for lit in (0, 0, ~0, ~1, ~1, 2, ~2):
        _issue(proto, [lit])
    return proto, _resource(proto, 3, [3, 3, 2, 2, 2, 1, 3])


def test_offset_reversed_holey_clock_signed_guards_and_rounding():
    proto, index = _signed()
    source = proto.SerializeToString()
    assert derive(proto, index, 1, 4) == ({0: 1, 1: -1}, 0)
    assert derive(proto, index, 1, 3) is None
    assert derive(proto, index, 2, 4) is None
    assert derive(proto, index, 1, 6) is None
    windows = [(index, 1, 4)]
    assert list(discover(proto)) == windows
    assert census(proto) == (
        windows,
        {
            "resources": 1,
            "issues": 6,
            "extra_overloads": 0,
            "all_fit": 0,
            "scanned": 1,
            "nontrivial": 1,
            "distinct": 1,
            "nonduplicate": 1,
            "dominated": 0,
            "skipped": 0,
            "retained": 1,
        },
    )
    assert proto.SerializeToString() == source


def test_census_direct_copy_vs_implied_by_projection():
    proto, index = _signed()
    # -2x + 2y + fixed_1 >= 0  implies  x-y <= 0.
    row = proto.constraints.add().linear
    row.vars.extend([0, 1, 2])
    row.coeffs.extend([-2, 2, 1])
    row.domain.extend([0, (1 << 63) - 1])
    windows, report = census(proto)
    assert not windows and report["nonduplicate"] == 0
    # Replacing fixed_1 by clock <= 3 and raising the lower bound by two
    # gives the same projected inequality without a direct copy.
    row.vars[-1] = 3
    row.domain[0] = 2
    windows, report = census(proto)
    assert not windows and report["nonduplicate"] == report["dominated"] == 1
    proto.constraints[-1].enforcement_literal.append(0)
    assert list(discover(proto)) == [(index, 1, 4)]


def test_dominated_nested_window_and_constant_starts():
    proto = _model()
    _issue(proto, offset=0, coeff=0)
    _issue(proto, [0], offset=0, coeff=0)
    _issue(proto, [1], offset=1, coeff=0)
    index = _resource(proto, 1, [1, 1, 1])
    assert derive(proto, index, 0, 1) == ({0: 1}, 0)
    assert derive(proto, index, 0, 2) == ({0: 1, 1: 1}, 1)
    windows, report = census(proto)
    assert windows == [(index, 0, 1)]
    assert report["scanned"] == 3 and report["dominated"] == 1


def test_contradiction_and_omitted_members():
    proto = _model()
    for guards in ([], [0, 1], [1], [~1]):
        _issue(proto, guards, offset=-1, coeff=0)
    # Neither two guards nor a malformed endpoint may count as mandatory.
    proto.constraints[2].interval.end.offset += 1
    index = _resource(proto, 1, [1, 1, 1, 1])
    assert derive(proto, index, -1, 0) == ({1: -1}, -1)
    proto.constraints[3].ClearField("enforcement_literal")
    assert derive(proto, index, -1, 0) == ({}, -1)


@pytest.mark.parametrize("bad", ["guard", "capacity", "negative", "variable"])
def test_reject_unsupported_resource(bad):
    proto, index = _signed()
    constraint = proto.constraints[index]
    if bad == "guard":
        constraint.enforcement_literal.append(0)
    elif bad == "negative":
        constraint.cumulative.demands[-1].offset = -1
    else:
        expr = constraint.cumulative.capacity if bad == "capacity" else constraint.cumulative.demands[-1]
        expr.vars.append(0)
        expr.coeffs.append(1)
    assert derive(proto, index, 1, 4) is None
    assert list(discover(proto)) == []


def test_duplicate_references_are_not_double_charged_and_replay_validates_indices():
    proto = _model()
    _issue(proto, [0])
    index = _resource(proto, 1, [1])
    resource = proto.constraints[index].cumulative
    resource.intervals.extend([0] * 4)
    resource.demands.extend([resource.demands[0]] * 4)
    assert derive(proto, index, 1, 4) is None
    for args in ((-1, 1, 4), (index, 4, 1), (index, 4, 4), (0, 1, 4), (True, 1, 4)):
        assert derive(proto, *args) is None


def test_overload_between_sampled_endpoints():
    proto = _model()
    for tick in [*range(24), 15]:
        _issue(proto, offset=tick, coeff=0)
    _resource(proto, 1, [1] * 25)
    windows, stats = census(proto)
    assert stats["extra_overloads"] == 1
    assert derive(proto, *windows[0]) == ({}, -1)
    proto.constraints[-1].cumulative.capacity.offset = 2
    windows, stats = census(proto)
    assert not windows and stats["all_fit"] == 1


def test_negative_offset_of_affine_capacity_cannot_prove_overload():
    proto = _model()
    _issue(proto, coeff=0)
    index = _resource(proto, -1, [1])
    capacity = proto.constraints[index].cumulative.capacity
    capacity.vars.append(3)
    capacity.coeffs.append(1)
    # x=3 gives a capacity of two, so the mandatory job fits.
    assert derive(proto, index, 4, 5) is None
