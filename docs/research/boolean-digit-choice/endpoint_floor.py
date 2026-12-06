"""Replay necessary arithmetic service, startup and drain bounds on two native exports."""

import argparse
import json
import sys
from collections import Counter, defaultdict, deque
from hashlib import sha256
from pathlib import Path

from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "packages/cpsat_lab"), str(ROOT / "docs/research/native-proof-strength")]
from cpsat_lab.choice_windows import _arcs
from choice_lags import add_choice_lags
from drain import store_paths
from endpoint import WEIGHT, max_credit, resource_issues
from global_service import relative_bounds
from startup_choices import launch_bounds

SOURCES = {
    "full": "31d55cb5e1e93962619d362388b06ce5494fbdfe749898d190a3d3ca7f910b41",
    "protected": "375a8b6e6e14f0e826d360d674b79fb39b6b52b0167701930b66f11937a73d7d",
}
CAP = 883
WIDTH = 3
THRESHOLD = WIDTH + 1


def implied_tails(model, bounds, upper, clocks):
    n = len(model.variables)
    base = [min(THRESHOLD, upper + bounds[n + v]) for v in range(n)]
    reverse = defaultdict(list)
    arcs = _arcs(model)
    for u, v, lag in arcs[frozenset()]:
        if u != v and lag >= 0:
            reverse[v].append((u, lag))

    def branch(selected, sibling):
        facts = frozenset((selected, ~sibling))
        more = defaultdict(list)
        for guards in (frozenset([selected]), frozenset([~sibling]), facts):
            for u, v, lag in arcs.get(guards, ()):
                if u != v and lag >= 0:
                    more[v].append((u, lag))
        tail = base.copy()
        queue = deque(more)
        while queue:
            target = queue.popleft()
            for source, lag in (*reverse.get(target, ()), *more.get(target, ())):
                bound = min(THRESHOLD, tail[target] + lag)
                if bound > tail[source]:
                    tail[source] = bound
                    queue.append(source)
        return tail

    result = {v: base[v] for v in clocks}
    groups = {}
    for row in model.constraints:
        if row.HasField("exactly_one") and not row.enforcement_literal:
            left, right = row.exactly_one.literals
            assert max(left, ~left) != max(right, ~right)
            a, b = branch(left, right), branch(right, left)
            improved = [v for v in clocks if min(a[v], b[v]) > result[v]]
            for v in improved:
                result[v] = min(a[v], b[v])
            groups[row.name] = len(improved)
    return result, groups


def prove(path, name, *, cap=CAP):
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    if digest != SOURCES[name]:
        raise ValueError(f"unexpected {name} model digest: {digest}")
    result = source_floor(raw, name, cap)
    assert result["launch"][-1]["status"] == "OPTIMAL"
    return result


def source_floor(raw, name, horizon_cap, launch_width=WIDTH, *, allow_unowned=False):
    """Certify the native arithmetic core after accounting for startup and final stores."""
    if not __debug__:
        raise RuntimeError("source certificate requires its verification assertions")
    digest = sha256(raw).hexdigest()
    source = cp_model_pb2.CpModelProto.FromString(raw)
    (end,) = source.objective.vars
    assert list(source.objective.coeffs) == [1] and source.objective.scaling_factor == 1
    assert source.objective.offset == 0 and source.variables[end].domain[0] >= 2 * WIDTH
    assert 0 < launch_width <= source.variables[end].domain[0] - WIDTH
    start = list(launch_bounds(raw, horizon_cap, launch_width, 0.2))
    assert start[-1]["width"] == launch_width
    booleans = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    lags = add_choice_lags(source, booleans)
    upper, bounds, ordinary, guarded, conditional = relative_bounds(source, end)
    issues = resource_issues(source, bounds, conditional)
    arithmetic = [x for x in issues if x.resource in WEIGHT]
    stores = [x for x in issues if x.resource == "cumul_store"]
    assert len({x.start for x in stores}) == len(stores) and all(x.guard is None and x.deadline < upper for x in stores)
    cost = Counter()
    for x in arithmetic:
        if x.guard is not None:
            cost[x.guard] += WEIGHT[x.resource]
    switches = {g for g in cost if g >= 0 and cost[g] == cost[~g]}
    core = [x for x in arithmetic if x.guard is None or max(x.guard, ~x.guard) in switches]
    assert all(source.variables[x.start].domain[0] >= 0 and x.deadline < upper for x in core)
    mass = sum(WEIGHT[x.resource] for x in core if x.guard is None or x.guard >= 0)
    late = [x for x in core if x.deadline >= upper - WIDTH]
    tails, groups = implied_tails(source, bounds, upper, {x.start for x in late})
    remaining = [x for x in late if tails[x.start] < THRESHOLD]
    owners = store_paths(remaining, stores, ordinary, guarded, upper)
    unowned = [x for x in remaining if not owners[x.interval]]
    if unowned and not allow_unowned:
        raise ValueError("late core arithmetic lacks a proved path to a mandatory store")
    remaining = [x for x in remaining if owners[x.interval]]
    unowned_cost = Counter()
    for x in unowned:
        unowned_cost[x.guard] += WEIGHT[x.resource]
    unowned_credit = max_credit(unowned_cost, switches)
    credits = []
    for tick in (upper - 2, upper - 1):
        costs = defaultdict(Counter)
        for x in remaining:
            owner, lag = min(owners[x.interval].items())
            if max(x.release, upper - WIDTH) <= tick - lag:
                costs[owner][x.guard] += WEIGHT[x.resource]
        credits.append(sum(sorted((max_credit(c, switches) for c in costs.values()), reverse=True)[:2]))
    rhs = mass + 60 * (WIDTH + launch_width) - start[-1]["upper"] - min(60 * WIDTH, sum(credits) + unowned_credit)
    return {
        "source": name,
        "sha256": digest,
        "source_domain_floor": source.variables[end].domain[0],
        "horizon_cap": horizon_cap,
        "switches": len(switches),
        "balanced_intervals": len(core),
        "core_mass": mass,
        "lag_rows": lags,
        "launch": start,
        "late_intervals": len(late),
        "excluded_by_choice": len(late) - len(remaining) - len(unowned),
        **({"unowned_intervals": len(unowned), "unowned_credit": unowned_credit} if allow_unowned else {}),
        "per_choice_improved_clocks": groups,
        "owned_intervals": len(remaining),
        "drain_upper_by_store_tick": credits,
        "capacity_rhs": rhs,
        "unconditional_floor": min(horizon_cap + 1, (rhs + 59) // 60),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="contains full/model.pb and protected/model.pb")
    args = parser.parse_args()
    print(json.dumps([prove(args.directory / name / "model.pb", name) for name in SOURCES], indent=2))
