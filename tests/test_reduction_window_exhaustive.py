"""Check K1 against direct per-tick placement on tiny unit-interval models."""

from collections import Counter
from dataclasses import dataclass
from itertools import combinations, product
from random import Random

from ortools.sat import cp_model_pb2

from scripts.research.reduction_windows import derive, discover


@dataclass(frozen=True)
class Job:
    guards: tuple[int, ...] = ()
    clock: int | None = None
    offset: int = 0
    scale: int = 1
    demand: int = 1


def _model(domains, jobs, capacity):
    model = cp_model_pb2.CpModelProto()
    for domain in domains:
        model.variables.add(domain=domain)
    for job in jobs:
        interval = model.constraints.add(enforcement_literal=job.guards).interval
        if job.clock is not None:
            interval.start.vars.append(job.clock)
            interval.start.coeffs.append(job.scale)
        interval.start.offset = job.offset
        interval.size.offset = 1
        interval.end.CopyFrom(interval.start)
        interval.end.offset += 1
    resource = model.constraints.add().cumulative
    resource.capacity.offset = capacity
    for index, job in enumerate(jobs):
        resource.intervals.append(index)
        resource.demands.add(offset=job.demand)
    return model


def _values(domain):
    for lo, hi in zip(domain[::2], domain[1::2], strict=True):
        yield from range(lo, hi + 1)


def _check(domains, jobs, capacity):
    model = _model(domains, jobs, capacity)
    source = model.SerializeToString()
    selected = list(discover(model))
    assert selected == list(discover(model))
    # Check even windows missed by the search or discarded as redundant.
    rows = []
    for start, end in combinations(range(-3, 7), 2):
        row = derive(model, len(jobs), start, end)
        if row is not None:
            rows.append(row)
    for window in selected:
        row = derive(model, *window)
        assert row is not None
        rows.append(row)
    assert source == model.SerializeToString()

    feasible = {}
    for assignment in product(*map(_values, domains)):
        usage = Counter()
        for job in jobs:
            if all(assignment[g] if g >= 0 else not assignment[~g] for g in job.guards):
                tick = job.offset
                if job.clock is not None:
                    tick += job.scale * assignment[job.clock]
                usage[tick] += job.demand
        if max(usage.values(), default=0) > capacity:
            continue
        feasible[assignment] = max(usage, default=-1) + 1
        for coefficients, upper in rows:
            assert all(index >= 0 for index in coefficients)
            assert sum(c * assignment[k] for k, c in coefficients.items()) <= upper, (jobs, assignment, coefficients)
    return feasible, selected


def test_shared_setup_split_lanes_and_two_tick_alternative():
    # A shared setup, two independent lanes or one vector issue, and an
    # optional two-tick pair. The pair's second issue starts at clock + 1.
    jobs = [
        Job(),
        Job((0,), clock=2),
        Job((0,), clock=3),
        Job((~0,), clock=4),
        Job((1,), clock=5),
        Job((1,), clock=5, offset=1),
    ]
    feasible, selected = _check([(0, 1)] * 5 + [(0, 0)], jobs, 2)
    # 1 + 2x + (1-x) + 2y <= 4. Only x = y = 1 is impossible.
    assert selected
    assert {a[:2] for a in feasible} == {(0, 0), (1, 0), (0, 1)}
    assert min(feasible.values()) == 1
    assert min(end for a, end in feasible.items() if a[0] or a[1]) == 2
    assert any(a[0] and a[2] != a[3] for a in feasible)


def test_conjunction_cannot_be_charged_to_either_literal_alone():
    jobs = [Job(), Job((0, 1)), Job((2,))]
    feasible, _ = _check([(0, 1)] * 3, jobs, 1)
    assert set(feasible) == {(0, 0, 0), (1, 0, 0), (0, 1, 0)}


def test_every_assignment_survives_random_weighted_windows():
    rng = Random(731)
    domains = [(0, 1)] * 3 + [(0, 2), (0, 0, 2, 2)]
    guards = [(), (0,), (1,), (2,), (~0,), (~1,), (~2,)]
    exercised = 0
    for _ in range(60):
        jobs = [
            Job(
                rng.choice(guards),
                clock=rng.choice([None, 3, 4]),
                offset=rng.randrange(3),
                scale=rng.choice([-1, 1, 2]),
                demand=rng.choice([1, 1, 2]),
            )
            for _ in range(rng.randint(4, 9))
        ]
        feasible, selected = _check(domains, jobs, rng.randint(1, 3))
        if feasible and selected:
            exercised += 1
    assert exercised > 0
