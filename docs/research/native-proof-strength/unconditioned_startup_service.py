"""Replay the unconditioned native startup with shared clock channels and an exact terminal calendar."""

import argparse
from collections import Counter, defaultdict
import heapq
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import close_bounds, objective_cap, read_model, require, tighten
from global_service import geometry
from joint_flow import active as enabled, replay as replay_native
from prefix import CAPACITY, project, task_list
from prefix_idle import check_assignment
from startup_choices import encoding_rows
from startup_service import active, arithmetic_core, fixed_mode_network
from startup_shared_clock_lp import shared_clock_rows
from startup_static_lp import NATIVE_SOURCE_SHA, channels, strengthen

HERE = Path(__file__).resolve().parent
WIDTH, H = 14, 882


def middle_matching(jobs, capacity, start, stop):
    by_release = defaultdict(list)
    for clock, low, high in jobs:
        require(start <= low <= high < stop, "unexpected middle deadline")
        by_release[low].append((high, clock))
    waiting = []
    placed = []
    for tick in range(start, stop):
        for job in by_release[tick]:
            heapq.heappush(waiting, job)
        for _ in range(min(capacity, len(waiting))):
            deadline, clock = heapq.heappop(waiting)
            require(tick <= deadline, "middle deadline missed")
            placed.append((clock, tick))
    require(not waiting, "middle matching incomplete")
    require(len(placed) == len(jobs), "incomplete matching")
    return placed


def conflicts(proto, assignments, resource):
    counts = Counter()
    found = []
    for index, row in enumerate(proto.constraints):
        if not row.HasField("linear") or not enabled(row.enforcement_literal, assignments):
            continue
        data = row.linear
        if len(data.vars) != 2 or sorted(data.coeffs) != [-1, 1] or len(data.domain) != 2:
            continue
        pos = data.vars[list(data.coeffs).index(1)]
        neg = data.vars[list(data.coeffs).index(-1)]
        if pos not in resource or neg not in resource:
            continue
        difference = assignments[pos] - assignments[neg]
        if data.domain[0] <= difference <= data.domain[1]:
            continue
        src, dst, lag = (neg, pos, data.domain[0]) if difference < data.domain[0] else (pos, neg, -data.domain[1])
        deficit = assignments[src] + lag - assignments[dst]
        counts[resource[src] + "_to_" + resource[dst]] += 1
        found.append(
            dict(
                row_index=index,
                row_name=row.name,
                source_index=src,
                source=proto.variables[src].name,
                source_tick=assignments[src],
                destination_index=dst,
                destination=proto.variables[dst].name,
                destination_tick=assignments[dst],
                minimum_lag=lag,
                deficit=deficit,
            )
        )
    order = sorted(found, key=lambda item: (-item["deficit"], item["row_index"]))
    return {
        "rows": len(found),
        "by_engine": dict(sorted(counts.items())),
        "worst": order[0],
        "first_cross_engine": next(x for x in found if resource[x["source_index"]] != resource[x["destination_index"]]),
    }


def endpoint_network(source, tasks, modes, issue_dates, width=WIDTH, horizon=H):
    """Propagate native signed lags for a concrete tuple and two endpoint calendars.

    source already includes the selected makespan cap and checked choice-lag rows.
    For middle issue clocks only window membership is used.
    """
    binary = {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]}
    bounds, edges = fixed_mode_network(source, binary, modes)
    n = len(source.variables)
    active_clocks = {clock for _, clock, g in tasks if active(g, modes)}
    require(active_clocks == issue_dates.keys(), "expected one date for each active clock")
    for clock, tick in issue_dates.items():
        low, high = (width, horizon - 4) if width <= tick < horizon - 3 else (tick, tick)
        bounds[clock] = max(bounds[clock], low)
        bounds[n + clock] = max(bounds[n + clock], -high)
    bounds = close_bounds(bounds, edges, {})
    require(all(bounds[i] <= -bounds[n + i] for i in range(n)), "empty source clock hull")
    for target, terms in edges.items():
        require(all(bounds[target] >= bounds[origin] + lag for origin, lag in terms), "difference edge violated")
    return bounds, edges


def replay(directory):
    raw = read_model(directory / "native-control.pb.gz")
    require(sha256(raw).hexdigest() == NATIVE_SOURCE_SHA, "source digest mismatch")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    p = cp_model_pb2.CpModelProto.FromString(raw)
    goal, shifts, optional, drain, _ = geometry(raw)
    n = len(p.variables)
    binary = {i for i, v in enumerate(p.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(p, binary)
    objective_cap(p, H)
    tasks = task_list(p)
    _, _, root, unguarded, guarded, _ = tighten(p)
    fixture = json.loads((directory / "startup-service-calendar.json").read_bytes())
    early = {int(i): t for i, t in fixture["fixed_original"].items() if int(i) not in binary}
    bundle = json.loads(gzip.decompress((directory / "joint-flow-witness.json.gz").read_bytes()))
    old = next(w["assignment"] for w in bundle["witnesses"] if w["label"] == "advance-542")
    v = list(old[:n])
    increments = []
    shift_eq = next(row.linear for row in p.constraints if row.name == "total_shifted_ops_definition")
    guarded_clocks = defaultdict(set)
    for _, x, g in tasks:
        if g is not None:
            guarded_clocks[max(g, ~g)].add(x)
    for i, coeff in zip(shift_eq.vars, shift_eq.coeffs, strict=True):
        if i == shifts or v[i] or coeff != 1:
            continue
        clocks = guarded_clocks[i]
        if clocks and all(100 <= root[x] and old[x] < 850 for x in clocks):
            increments.append(i)
            if len(increments) == 3:
                break
    require(len(increments) == 3, "missing late shift modes")
    for i in increments:
        v[i] = 1
    v[shifts] = sum(v[i] for i, coeff in zip(shift_eq.vars, shift_eq.coeffs, strict=True) if coeff == 1)
    occupied = {clock for _, clock, g in tasks if active(g, v)}
    require(early.keys() <= occupied, "prefix contains an inactive issue")
    issue_dates = {i: early.get(i, old[i] if old[i] >= H - 3 else WIDTH) for i in occupied}
    bounds, _ = endpoint_network(p, tasks, v, issue_dates)
    symbols = {}
    model = project(p, root, unguarded, guarded, tasks, WIDTH, {}, artifacts=symbols)
    encoding = encoding_rows(p, model, symbols["guards"])
    symbols.update(tasks=tasks, clock_bounds=root, clock_count=n)
    groups = channels(model, symbols, WIDTH)
    local = strengthen(model, groups, "joint")
    families, equalities = shared_clock_rows(original, model, symbols, groups)
    values = [None] * len(model.proto.variables)
    for (clock, t), symbol in symbols["thresholds"].items():
        values[symbol.index] = int(bounds[clock] <= t)
    for i, symbol in symbols["guards"].items():
        values[symbol.index] = v[i]
    for (task, t), symbol in symbols["issues"].items():
        _, clock, g = tasks[task]
        values[symbol.index] = int(bounds[clock] == t and active(g, v))
    for i, value in enumerate(values):
        if value is None:
            dom = model.proto.variables[i].domain
            require(dom[0] == dom[-1], "unassigned projection variable")
            values[i] = dom[0]
    check_assignment(model, values)
    calendar = defaultdict(Counter)
    for e, x, g in tasks:
        if active(g, v):
            calendar[e][bounds[x]] += 1
    for e, by_tick in calendar.items():
        require(
            all(count <= CAPACITY[e] for t, count in by_tick.items() if t < WIDTH or t >= H - 3), "endpoint capacity"
        )
    core = arithmetic_core(tasks, v)
    require(
        sum(8 if e == "cumul_valu" else 1 for e, _ in core) == drain["required_arithmetic_lanes"], "wrong core weight"
    )
    jobs = defaultdict(list)
    resource = {}
    hints = {}
    for e, clock, g in tasks:
        if not active(g, v):
            continue
        require(clock not in resource, "active issue clock appears more than once")
        resource[clock] = e
        if WIDTH <= bounds[clock] < H - 3:
            jobs[e].append((clock, bounds[clock], -bounds[n + clock]))
        else:
            hints[clock] = bounds[clock]
    middle = {}
    for e, items in jobs.items():
        placed = middle_matching(items, CAPACITY[e], WIDTH, H - 3)
        hints.update(placed)
        middle[e] = len(placed)
    require(hints.keys() == resource.keys(), "missing issue clocks")
    # For the full-model diagnostic, keep the remaining coordinates of the original
    # advance-542 assignment. Diagnostics about direct issue pairs do not use this completion.
    combined = v.copy()
    for clock, tick in hints.items():
        combined[clock] = tick
    require(combined[goal] == H and all(combined[i] == v[i] for i in binary), "mode or makespan changed")
    full = replay_native(original, combined)
    for engine in CAPACITY:
        require(full["resources"][engine]["overloaded_ticks"] == 0, "raw issue capacity exceeded")
    wfloor = (
        drain["required_arithmetic_lanes"]
        - (H - 3 - WIDTH) * sum(CAPACITY[e] * (8 if e == "cumul_valu" else 1) for e in ("cumul_alu", "cumul_valu"))
        - drain["three_clock_arithmetic_upper"]
    )
    require(len(values) == 47105 and wfloor == 691 and sum(v[i] for i in optional) == 0, "service geometry changed")
    early_optional = {g for e, x, g in tasks if e == "cumul_valu" and g in optional and bounds[x] < WIDTH}
    middle_charges = sum(v[bit] for bit in optional.keys() - early_optional)
    net = sum(8 if e == "cumul_valu" else 1 for e, x in core if bounds[x] < WIDTH) - 8 * middle_charges
    require(net >= wfloor, "insufficient startup service after optional middle charges")
    windows = {}
    for e, c in calendar.items():
        windows[e] = dict(
            startup=sum(c[t] for t in range(WIDTH)),
            middle=middle[e],
            middle_capacity=CAPACITY[e] * (H - 3 - WIDTH),
            drain=[c[t] for t in range(H - 3, H)],
        )
    report = dict(
        source_sha256=NATIVE_SOURCE_SHA,
        horizon=H,
        width=WIDTH,
        required_core_weight=wfloor,
        net_startup=net,
        compulsory_work=drain["required_arithmetic_lanes"],
        drain_upper=drain["three_clock_arithmetic_upper"],
        shift_count=v[shifts],
        optional_vectors=sum(v[i] for i in optional),
        changed_shift_modes=[(i, p.variables[i].name) for i in increments],
        windows=windows,
        issue_clocks=len(hints),
        original_binary_variables=len(binary),
        shared_clock_families=len(families),
        shared_equalities=len(equalities),
        local_rows=local,
        variables=len(values),
        rows=len(model.proto.constraints),
        encoding=encoding,
        projection_point_sha256=sha256(bytes(values)).hexdigest(),
        raw_replay=full,
        direct_issue_conflicts=conflicts(original, combined, resource),
    )
    point = dict(
        source_sha256=NATIVE_SOURCE_SHA,
        original_variable_count=n,
        original_values=combined,
        active_issue_clock_ids=sorted(hints),
        binary_source_ids=sorted(binary),
        makespan_index=goal,
        total_shifted_ops_index=shifts,
    )
    return report, point


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emit", choices=("report", "point"), help="emit one regenerated gzip fixture on stdout")
    args = parser.parse_args()
    report, point = replay(HERE)
    artifacts = {"report": report, "point": point}
    if args.emit:
        data = json.dumps(artifacts[args.emit], sort_keys=True, separators=(",", ":")).encode()
        sys.stdout.buffer.write(gzip.compress(data, mtime=0))
    else:
        for name, data in artifacts.items():
            payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
            path = HERE / ("unconditioned-startup-" + name + ".json.gz")
            require(gzip.decompress(path.read_bytes()) == payload, "archived " + name + " differs")
        print(json.dumps(report, indent=2))
