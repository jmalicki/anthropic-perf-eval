"""Check that cutoff projection respects holes and only soundly active guards."""

from ortools.sat import cp_model_pb2 as pb

from experiment import CLOCK, intersect, models
from scripts.research.temporal_domain_closure import temporal_bounds


def main():
    # Enumerate hole-preserving intersections against set intersection.
    source = (-4, -2, 0, 1, 5, 9)
    allowed = {v for a, b in zip(source[::2], source[1::2], strict=True) for v in range(a, b + 1)}
    for lo in range(-5, 11):
        for hi in range(lo, 11):
            revised = intersect(source, lo, hi)
            actual = {v for a, b in zip(revised[::2], revised[1::2], strict=True) for v in range(a, b + 1)}
            assert actual == allowed.intersection(range(lo, hi + 1))

    m = pb.CpModelProto()
    for i, (name, domain, value) in enumerate(
        (("c0", (0, 2, 5, 10), 5), ("c1", (0, 10), 0), ("fixed", (0, 0), 0), ("unresolved", (0, 1), 1))
    ):
        m.variables.add(name=name, domain=domain)
        m.solution_hint.vars.append(i)
        m.solution_hint.values.append(value)
    for guard, lag in (((~2,), 3), ((2,), 8), ((3,), 5), ((~2, 3), 5)):
        row = m.constraints.add(enforcement_literal=guard).linear
        row.vars.extend((0, 1))
        row.coeffs.extend((1, -1))
        row.domain.extend((lag, (1 << 63) - 1))
    lo, hi, edges = temporal_bounds(m, (0, 8))
    assert (lo[0], hi[0], hi[1], edges) == (3, 8, 5, 1)
    assert intersect(m.variables[0].domain, lo[0], hi[0]) == (5, 8)

    baseline, candidate, receipt = models()
    assert baseline.constraints == candidate.constraints
    assert baseline.objective == candidate.objective
    assert not baseline.HasField("solution_hint") and not candidate.HasField("solution_hint")
    assert receipt["extra_clock_domains_edited"] == 1336
    assert all(
        a.domain == b.domain
        for a, b in zip(baseline.variables, candidate.variables, strict=True)
        if not CLOCK.fullmatch(a.name)
    )


if __name__ == "__main__":
    main()
