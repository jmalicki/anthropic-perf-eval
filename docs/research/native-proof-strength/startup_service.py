"""Replay a width-14 native startup and conditional service release ceilings."""

from collections import Counter, defaultdict
import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import WEIGHT, close_bounds, objective_cap, read_model, require, signed_precedences, tighten
from prefix import CAPACITY, project, task_list
from prefix_idle import calendar, check_assignment
from startup_choices import encoding_rows


def active(guard, values):
    return guard is None or values[max(guard, ~guard)] == int(guard >= 0)


def fixed_mode_network(source, booleans, reference):
    _, direct, ordinary, guarded = signed_precedences(source)
    for owner, arms in guarded.items():
        for literal, edges in arms.items():
            if active(literal, reference):
                ordinary[owner].update(edges)
    n = len(source.variables)
    for i in booleans:
        direct[i], direct[n + i] = reference[i], -reference[i]
    return close_bounds(direct, ordinary, {}), ordinary


def arithmetic_core(tasks, reference):
    charges = Counter()
    for engine, _, literal in tasks:
        if literal is not None:
            charges[literal] += WEIGHT.get(engine, 0)
    return [
        (engine, clock)
        for engine, clock, literal in tasks
        if engine in WEIGHT
        and active(literal, reference)
        and (literal is None or charges[literal] == charges[~literal])
    ]


def release_ceiling(bounds, core, width):
    counts = {}
    for engine in WEIGHT:
        release = Counter(bounds[clock] for resource, clock in core if resource == engine)
        require(min(release) >= 0, "unexpected negative issue clock")
        available = issued = 0
        for t in range(width):
            available += release[t]
            issued += min(CAPACITY[engine], available - issued)
        counts[engine] = issued
    return {**counts, "weighted": sum(WEIGHT[e] * count for e, count in counts.items())}


def partial_mode_ceiling(source, tasks, sparse, assumptions, width):
    _, bounds, ordinary, guarded = signed_precedences(source)
    for clock, tick in sparse.items():
        bounds[clock] = max(bounds[clock], tick)
    complements = defaultdict(list)
    for owner, arms in guarded.items():
        for literal, edges in arms.items():
            i = max(literal, ~literal)
            if i in assumptions and assumptions[i] == int(literal >= 0):
                ordinary[owner].update(edges)
            if literal >= 0 and ~literal in arms:
                complements[owner].append((edges, arms[~literal]))
    bounds = close_bounds(bounds, ordinary, complements)
    charges = Counter()
    for engine, _, literal in tasks:
        if literal is not None:
            charges[literal] += WEIGHT.get(engine, 0)
    # An unresolved Boolean may contribute both issue arms to this upper bound.
    possible = [
        (e, clock)
        for e, clock, literal in tasks
        if e in WEIGHT
        and (
            literal is None
            or (
                charges[literal] == charges[~literal]
                and assumptions.get(max(literal, ~literal), int(literal >= 0)) == int(literal >= 0)
            )
        )
    ]
    return release_ceiling(bounds, possible, width)


def replay(directory):
    fixture = json.loads((directory / "startup-service-calendar.json").read_text())
    width = len(fixture["lanes"])
    raw = read_model(directory / "native-control.pb.gz")
    require(hashlib.sha256(raw).hexdigest() == fixture["source_sha256"], "source digest mismatch")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    reference_data = json.loads(gzip.decompress((directory / "joint-flow-witness.json.gz").read_bytes()))
    (witness,) = [w for w in reference_data["witnesses"] if w["label"] == "advance-542"]
    reference = witness["assignment"]
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, booleans)
    objective_cap(source, fixture["target"])
    tasks = task_list(source)
    core = arithmetic_core(tasks, reference)
    require(sum(WEIGHT[e] for e, _ in core) == 52655, "source core differs")
    active_clocks = defaultdict(set)
    for e, clock, guard in tasks:
        if active(guard, reference):
            active_clocks[e].add(clock)
    bounds, edges = fixed_mode_network(source, booleans, reference)
    anchors = fixture["anchors"]
    sparse = {}
    for i, name, date, e in zip(
        anchors["ids"], anchors["clocks"], anchors["min_dates"], anchors["engines"], strict=True
    ):
        require(i in active_clocks[e] and source.variables[i].name == name, "wrong service clock")
        require(date == min(width, reference[i]), "wrong reference date")
        sparse[i] = date
    ceilings = {}
    for label, engines in (
        ("open", ()),
        ("flow", ("cumul_flow",)),
        ("load", ("cumul_load",)),
        ("flow_load", ("cumul_flow", "cumul_load")),
        ("ten_anchors", ()),
    ):
        lower = bounds.copy()
        dates = (
            sparse
            if label == "ten_anchors"
            else {i: min(width, reference[i]) for e in engines for i in active_clocks[e]}
        )
        for i, date in dates.items():
            lower[i] = max(lower[i], date)
        ceilings[label] = release_ceiling(close_bounds(lower, edges, {}), core, width)
    require(ceilings["ten_anchors"]["weighted"] == anchors["upper"], "service bound differs")

    supports = fixture["partial_mode_guards"]
    partial = {}
    for label, indices in (("open_modes", []), ("seven_modes", supports)):
        assumptions = {}
        for i in indices:
            require(i in booleans and reference[i] == 0, "unverified guard value")
            assumptions[i] = 0
        partial[label] = partial_mode_ceiling(source, tasks, sparse, assumptions, width)
    require(partial["seven_modes"]["weighted"] < 691, "guarded mode support is insufficient")

    fixes = {int(i): value for i, value in fixture["fixed_original"].items()}
    early = {i: t for i, t in fixes.items() if i not in booleans}
    all_active = set.union(*active_clocks.values())
    require(early.keys() <= all_active and all(0 <= t < width for t in early.values()), "invalid prefix")
    require(all(v == reference[i] for i, v in fixes.items() if i in booleans), "choice differs")
    lower = bounds.copy()
    for i in all_active:
        lower[i] = max(lower[i], early.get(i, width))
        if i in early:
            lower[len(source.variables) + i] = max(lower[len(source.variables) + i], -early[i])
    lower = close_bounds(lower, edges, {})
    _, _, roots, ordinary, guards, _ = tighten(source)
    symbols = {}
    model = project(source, roots, ordinary, guards, tasks, width, {}, artifacts=symbols)
    encoding = encoding_rows(source, model, symbols["guards"])
    values = [None] * len(model.proto.variables)
    for (i, tick), symbol in symbols["thresholds"].items():
        values[symbol.index] = int(lower[i] <= tick)
    for i, symbol in symbols["guards"].items():
        values[symbol.index] = reference[i]
    for (j, tick), symbol in symbols["issues"].items():
        _, i, literal = tasks[j]
        values[symbol.index] = int(lower[i] == tick and active(literal, reference))
    for i, value in enumerate(values):
        if value is None:
            domain = model.proto.variables[i].domain
            require(domain[0] == domain[-1], "unassigned projection variable")
            values[i] = domain[0]
    check_assignment(model, values)
    engines, lanes = calendar((source, roots, ordinary, guards, tasks), symbols, width, values)
    require(lanes == fixture["lanes"] and sum(lanes) == fixture["core"], "startup work differs")
    return {
        "release_ceilings": ceilings,
        "ten_anchor_partial_mode_ceilings": partial,
        "core": sum(lanes),
        "lanes": lanes,
        "engines": engines,
        "encoding": encoding,
        "variables": len(values),
        "constraints": len(model.proto.constraints),
        "assignment_sha256": hashlib.sha256(bytes(values)).hexdigest(),
        "source_sha256": fixture["source_sha256"],
    }


if __name__ == "__main__":
    print(json.dumps(replay(Path(__file__).resolve().parent), indent=2))
