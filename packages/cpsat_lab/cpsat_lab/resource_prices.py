"""Price an anchored unit-resource window with one case split per choice group."""

from dataclasses import dataclass

from .resource_lags import _known_values, _open_paths, _paths, _relative_job_windows, _resource


@dataclass(frozen=True)
class UnitWindowPrice:
    """capacity * (target - source - release - tail + 1) covers charged unit jobs."""

    source: int
    target: int
    release: int
    tail: int
    capacity: int
    common_jobs: tuple[int, ...]
    # Each tuple contains a group of (selection literal, extra interval row IDs).
    groups: tuple[tuple[tuple[int, tuple[int, ...]], ...], ...]


def price_unit_window(source, *, before, after, resource_row, release, tail, exactly_one):
    """Return a checked count using a baseline and each single choice arm.

    A job found in every arm of one complete choice is unconditional. Remaining
    jobs are credited to at most one group, so all prices can be added safely.
    The result can be weaker than considering joint assignments to many groups.
    """
    model, fixed, paths = _open_paths(source, ())
    if any(type(x) is not int for x in (before, after, release, tail)) or any(
        x < -1 or x >= len(model.variables) for x in (before, after)
    ):
        raise ValueError("invalid source or target window coordinates")

    def jobs(fixed, paths):
        cap, members = _resource(model, resource_row, fixed)
        dates = _relative_job_windows(
            members, paths.distances(before, reverse=False), paths.distances(after, reverse=True)
        )
        return cap, {j for j, (r, t) in dates.items() if r >= release and t >= tail}

    capacity, common = jobs(fixed, paths)
    alternatives = []
    for idx in exactly_one:
        if type(idx) is not int or not 0 <= idx < len(model.constraints):
            raise ValueError("invalid choice row")
        row = model.constraints[idx]
        if not row.HasField("exactly_one") or row.enforcement_literal:
            raise ValueError("expected an unguarded exactly-one choice")
        literals = tuple(row.exactly_one.literals)
        if not literals or len(set(literals)) != len(literals):
            raise ValueError("expected distinct choice literals")
        arms = []
        for i, lit in enumerate(literals):
            guards = [v if i == j else ~v for j, v in enumerate(literals)]
            arm_fixed = _known_values(model, guards)
            cap, found = jobs(arm_fixed, _paths(model, arm_fixed))
            if cap != capacity:
                raise ValueError("resource capacity changed across the choice")
            arms.append((lit, found))
        common |= set.intersection(*(s for _, s in arms))
        alternatives.append(arms)
    taken = set(common)
    charges = []
    for arms in alternatives:
        this = tuple((literal, tuple(sorted(found - taken))) for literal, found in arms)
        taken.update(j for _, extra in this for j in extra)
        charges.append(this)
    # An empty branch gives no lower bound on the (possibly negative) signed
    # span. Require a nonempty guaranteed count in every covered assignment.
    if not common and not any(all(extra for _, extra in group) for group in charges):
        raise ValueError("the window could be empty for a selected combination")
    return UnitWindowPrice(before, after, release, tail, capacity, tuple(sorted(common)), tuple(charges))
