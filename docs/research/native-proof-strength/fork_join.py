"""Infer a common producer-to-join lag from compulsory unit LOADs on parallel source paths."""

import argparse
from collections import defaultdict
from hashlib import sha256
import heapq
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import close_bounds, objective_cap, read_model, require, tighten
from prefix import CAPACITY, task_list
from startup_service import fixed_mode_network
from cpsat_lab import compare_models, compare_proof_effort
from scripts.research.cpsat_schedule_crossover import hint_values, verify_assignment

HERE = Path(__file__).resolve().parent
SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
RESERVE = "c1914ff723e6f5fee4d7458cd0f09577a02e7b16927b4e0cc3b05238b8fcb78a"


def unit_arcs(model):
    successors = defaultdict(dict)
    for row_index, row in enumerate(model.constraints):
        if row.enforcement_literal or not row.HasField("linear") or not row.name.startswith("prec_raw_"):
            continue
        item = row.linear
        if len(item.vars) != 2 or sorted(item.coeffs) != [-1, 1] or item.domain[0] != 1:
            continue
        a, b = item.vars
        target, origin = (a, b) if item.coeffs[0] == 1 else (b, a)
        successors[origin][target] = row_index
    return successors


def source_forks(model):
    edges = unit_arcs(model)
    tasks = task_list(model)
    loads = {clock for engine, clock, literal in tasks if engine == "cumul_load" and literal is None}
    require(
        sum(e == "cumul_load" and g is None for e, _, g in tasks) == len(loads),
        "duplicate mandatory LOAD clocks",
    )
    # A path p -> L -> x -> q gives one required LOAD with p+1 <= L <= q-2.
    forks = defaultdict(set)
    for producer, children in edges.items():
        for load in children.keys() & loads:
            for next_clock in edges.get(load, ()):
                for join in edges.get(next_clock, ()):
                    forks[producer, join].add(load)
    return {pair: sorted(jobs) for pair, jobs in forks.items() if len(jobs) > CAPACITY["cumul_load"]}


def distance_graph(model):
    binary = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(model, binary)
    _, _, bounds, ordinary, _, _ = tighten(model)
    n = len(model.variables)
    graph = defaultdict(dict)
    for target, terms in ordinary.items():
        if target >= n:
            continue
        for origin, lag in terms:
            require(origin < n, "mixed signed clock coordinates")
            cost = bounds[target] - bounds[origin] - lag
            require(cost >= 0, "invalid difference potential")
            graph[origin][target] = min(graph[origin].get(target, cost), cost)
    return graph, bounds


def distances(source, targets, graph, bounds):
    todo = set(targets)
    frontier = [(0, source)]
    best = {source: 0}
    answer = {}
    while frontier and todo:
        cost, node = heapq.heappop(frontier)
        if cost != best[node]:
            continue
        if node in todo:
            answer[node] = bounds[node] - bounds[source] - cost
            todo.remove(node)
        for nxt, extra in graph.get(node, {}).items():
            alt = cost + extra
            if nxt not in best or alt < best[nxt]:
                best[nxt] = alt
                heapq.heappush(frontier, (alt, nxt))
    require(not todo, "unconnected candidate pair")
    return answer


def build(raw, expected=SOURCE):
    require(sha256(raw).hexdigest() == expected, "unexpected native source")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    forks = source_forks(model)
    proof = cp_model_pb2.CpModelProto.FromString(raw)
    graph, bounds = distance_graph(proof)
    targets = defaultdict(set)
    for a, b in forks:
        targets[a].add(b)
    rows = []
    for a, bs in sorted(targets.items()):
        baseline = distances(a, bs, graph, bounds)
        for b in sorted(bs):
            jobs = forks[a, b]
            cap = CAPACITY["cumul_load"]
            lag = 2 + (len(jobs) + cap - 1) // cap
            if baseline[b] >= lag:
                continue
            rows.append(dict(producer=a, join=b, loads=jobs, baseline=baseline[b], lag=lag))
            c = model.constraints.add(name=f"mandatory_load_fork_join_{a}_{b}").linear
            c.vars.extend([b, a])
            c.coeffs.extend([1, -1])
            c.domain.extend([lag, (1 << 63) - 1])
    hint = hint_values(model)
    verify_assignment(model, hint)
    return model, rows, len(forks)


def example_support(model, rows):
    hint = hint_values(model)
    row = min(rows, key=lambda r: (hint[r["join"]] - hint[r["producer"]] - r["lag"], r["producer"], r["join"]))
    edges = unit_arcs(model)
    a, b = row["producer"], row["join"]
    cumul = next(r.cumulative for r in model.constraints if r.name == "cumul_load")
    intervals = {
        model.constraints[i].interval.start.vars[0]: i
        for i in cumul.intervals
        if not model.constraints[i].enforcement_literal
    }
    paths = []
    for load in row["loads"]:
        x = min(x for x in edges[load] if b in edges[x])
        paths.append(
            dict(
                load_index=load,
                load=model.variables[load].name,
                cumulative_interval_index=intervals[load],
                intermediary=model.variables[x].name,
                rows=[
                    {"index": edges[z][y], "name": model.constraints[edges[z][y]].name}
                    for z, y in ((a, load), (load, x), (x, b))
                ],
            )
        )
    return dict(
        producer=model.variables[a].name,
        join=model.variables[b].name,
        baseline_lag=row["baseline"],
        strengthened_lag=row["lag"],
        donor_dates=[hint[a], hint[b]],
        compulsory_load_paths=paths,
        tight_in_donor=sum(hint[x["join"]] - hint[x["producer"]] == x["lag"] for x in rows),
    )


def short_difference_example(raw, example, horizon):
    """Check the tight graph-only lag for one concrete set of original guards."""
    proof = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(proof)
    binary = {i for i, v in enumerate(proof.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(proof, binary)
    objective_cap(proof, horizon)
    n = len(proof.variables)
    bounds, edges = fixed_mode_network(proof, binary, hint)
    names = {v.name: i for i, v in enumerate(proof.variables)}
    producer, join = names[example["producer"]], names[example["join"]]
    for clock, tick in ((producer, hint[producer]), (join, hint[producer] + example["baseline_lag"])):
        bounds[clock] = max(bounds[clock], tick)
        bounds[n + clock] = max(bounds[n + clock], -tick)
    bounds = close_bounds(bounds, edges, {})
    potential = bounds[:n]
    signed = potential + [-v for v in potential]
    require(all(v >= lo for v, lo in zip(signed, bounds, strict=True)), "signed potential violates a hull")
    require(
        all(signed[target] >= signed[origin] + lag for target, terms in edges.items() for origin, lag in terms),
        "guarded potential violates an active edge",
    )
    require(all(potential[i] == hint[i] for i in binary), "original mode changed")
    return dict(
        horizon=horizon,
        source_binary_variables=len(binary),
        producer=potential[producer],
        join=potential[join],
        load_ticks=[potential[r["load_index"]] for r in example["compulsory_load_paths"]],
        potential_sha256=sha256(json.dumps(potential, separators=(",", ":")).encode()).hexdigest(),
    )


def reduced_controls(directory):
    cases = [
        "cpsat-lab-reduced/native-model.pb.gz",
        "cpsat-lab-three-round/native-model.pb.gz",
        "cpsat-lab-lane-channel/sorted-3r-b16.pb.gz",
    ]
    out = []
    for case in cases:
        raw = read_model(directory / case)
        model = cp_model_pb2.CpModelProto.FromString(raw)
        forks = source_forks(model)
        out.append(dict(source=case, source_sha256=sha256(raw).hexdigest(), candidate_pairs=len(forks)))
    return out


def hull_impact(raw, candidate, rows):
    groups = {
        "all_variables": range(len(candidate.variables)),
        "issue_clocks": sorted({clock for _, clock, _ in task_list(candidate)}),
        "row_endpoints": sorted({r[key] for r in rows for key in ("producer", "join")}),
    }
    n = len(candidate.variables)
    (goal,) = candidate.objective.vars
    impacts = []
    for horizon in (None, 882):
        potentials = []
        for wire in (raw, candidate.SerializeToString(deterministic=True)):
            model = cp_model_pb2.CpModelProto.FromString(wire)
            binary = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
            add_choice_lags(model, binary)
            if horizon is not None:
                objective_cap(model, horizon)
            potentials.append(tighten(model)[2])
        before, after = potentials
        effects = {}
        for group, ids in groups.items():
            lower = [after[i] - before[i] for i in ids]
            upper = [after[n + i] - before[n + i] for i in ids]
            require(min(lower) >= 0 and min(upper) >= 0, "candidate widened a hull")
            effects[group] = dict(
                count=len(ids),
                lower_improved=sum(v > 0 for v in lower),
                upper_improved=sum(v > 0 for v in upper),
                max_lower_gain=max(lower),
                max_upper_gain=max(upper),
            )
        impacts.append(dict(horizon=horizon, makespan_lower=[before[goal], after[goal]], groups=effects))
    return impacts


def probes(raw, candidate, rows):
    reference = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(reference)
    example = min(rows, key=lambda r: (hint[r["join"]] - hint[r["producer"]] - r["lag"], r["producer"], r["join"]))
    a, b = example["producer"], example["join"]
    names = [reference.variables[i].name for i in (a, b)]
    metadata = dict(pair=names, checked_donor_dates=[hint[a], hint[b]])

    def measure(left, right, fixes=None, project=None):
        match = compare_models(
            left,
            right,
            stage="root",
            project=project or names,
            upper={"makespan": 882},
            fix=fixes,
            deterministic_budget=4,
            retain_domains=True,
        )
        report = match.report
        report["clock_domains"] = {
            label: {name: domain for group in sub["reported_domains"].values() for name, domain in group.items()}
            for label, sub in match.domains.items()
        }
        return report

    affected = sorted({reference.variables[r[key]].name for r in rows for key in ("producer", "join")})
    print(
        json.dumps(
            {
                "probe": "free_H882",
                "report": measure(reference, candidate, project="(?:" + "|".join(affected) + ")"),
                **metadata,
            }
        ),
        flush=True,
    )
    print(
        json.dumps(
            {
                "probe": "producer_at_donor_date",
                "report": measure(reference, candidate, {names[0]: hint[a]}),
                **metadata,
            }
        ),
        flush=True,
    )
    negative = []
    for m in (reference, candidate):
        cut = cp_model_pb2.CpModelProto()
        cut.CopyFrom(m)
        row = cut.constraints.add(name="probe_short_native_pair").linear
        row.vars.extend([b, a])
        row.coeffs.extend([1, -1])
        row.domain.extend([-(1 << 63), example["lag"] - 1])
        negative.append(cut)
    print(json.dumps({"probe": "short_pair", "report": measure(*negative), **metadata}), flush=True)
    print(
        json.dumps(
            {
                "probe": "free_original_objective",
                "report": compare_proof_effort(reference, candidate, deterministic_budget=4),
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure", action="store_true", help="run matched four-unit root and optimization probes")
    parser.add_argument(
        "--reserve", type=Path, help="use the alternate compiler export bound to the reserve source digest"
    )
    parser.add_argument(
        "--hulls", action="store_true", help="compare native signed-difference closure before and after the added rows"
    )
    args = parser.parse_args()
    raw = read_model(args.reserve or HERE / "native-control.pb.gz")
    expected = RESERVE if args.reserve else SOURCE
    model, rows, count = build(raw, expected)
    example = example_support(model, rows)
    print(
        json.dumps(
            dict(
                source_sha256=expected,
                example=example,
                graph_only_control=short_difference_example(raw, example, 884 if args.reserve else 882),
                reduced_controls=reduced_controls(HERE.parent),
                rows=rows,
                count=count,
                added=len(rows),
                candidate_sha256=sha256(model.SerializeToString(deterministic=True)).hexdigest(),
            )
        ),
        flush=True,
    )
    if args.hulls:
        print(json.dumps({"source_sha256": expected, "hulls": hull_impact(raw, model, rows)}))
    if args.measure:
        probes(raw, model, rows)
