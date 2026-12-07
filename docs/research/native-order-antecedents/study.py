"""Find and verify the fewest VALU date comparisons on a tight source path."""

import argparse
from collections import Counter, deque
from hashlib import sha256
import json
from pathlib import Path

from joint_flow_order import (
    cp_model_pb2,
    hint_values,
    makespan_objective,
    max_flow,
    read_model,
    require,
    tight_graph,
    verify_assignment,
)


CALENDAR_DIGESTS = {
    177: "133445cdbd00db813d374a095851218fe7f4f0af5e7c48f6bf0295703e57a783",
    542: "7d7715b3caaa09231f442cfb65962d50b9e48c4a85a82c7c73cbb0b644e80778",
}


def read_calendar(file, size, source_digest):
    raw = file.read_bytes()
    require(sha256(raw).hexdigest() == CALENDAR_DIGESTS[size], f"{size}-clock calendar digest mismatch")
    data = json.loads(raw)
    require(data["source_sha256"] == source_digest, "calendar source mismatch")
    changed = {int(i): tick for i, tick in data["advanced_active_clocks"].items()}
    require(len(changed) == size, "calendar size mismatch")
    return changed


def source_terms(model, index):
    row = model.constraints[index]
    if row.enforcement_literal or not row.HasField("linear"):
        return None
    terms = Counter()
    constant = 0
    for var, coefficient in zip(row.linear.vars, row.linear.coeffs, strict=True):
        domain = model.variables[var].domain
        if domain[0] == domain[-1]:
            constant += coefficient * domain[0]
        else:
            terms[var] += coefficient
    return {var: coefficient for var, coefficient in terms.items() if coefficient}, constant


def source_implies(model, before, after, lag, index):
    extracted = source_terms(model, index)
    if extracted is None:
        return False
    terms, constant = extracted
    expected = {before: -1, after: 1}
    domain = model.constraints[index].linear.domain
    return (terms == expected and domain[0] - constant >= lag) or (
        terms == {var: -c for var, c in expected.items()} and constant - domain[-1] >= lag
    )


def path(model, hint, goal, proposed=None, excluded=()):
    _, _, predecessors, _, orders = tight_graph(model, hint)
    orders = orders["cumul_valu"]
    queue = deque([(goal, 0)])
    distance = {goal: 0}
    successor = {}
    while queue:
        after, cost = queue.popleft()
        if distance[after] != cost:
            continue
        if model.variables[after].domain[0] == hint[after]:
            start = after
            break
        for before, lag, kind, index in (*predecessors[after], *orders[after]):
            is_order = kind == "cumul_valu"
            if is_order and (
                (before, after) in excluded or (proposed is not None and proposed[after] <= proposed[before])
            ):
                continue
            if not is_order and (kind != "linear" or not source_implies(model, before, after, lag, index)):
                continue
            next_cost = cost + is_order
            if next_cost >= distance.get(before, float("inf")):
                continue
            distance[before] = next_cost
            successor[before] = (after, lag, kind, index)
            (queue.append if is_order else queue.appendleft)((before, next_cost))
    else:
        return None
    arcs = []
    clock = start
    while clock != goal:
        after, lag, kind, index = successor[clock]
        arcs.append((clock, after, lag, kind, index))
        clock = after
    return start, arcs


def minimum_order_cut(model, hint, goal):
    _, _, predecessors, _, orders = tight_graph(model, hint)
    orders = orders["cumul_valu"]
    order_arcs = [(before, after) for after, edges in orders.items() for before, _, _, _ in edges]
    hard_capacity = len(order_arcs) + 1
    network = max_flow.SimpleMaxFlow()
    source = len(model.variables)
    for before, after in order_arcs:
        network.add_arc_with_capacity(before, after, 1)
    for after, edges in predecessors.items():
        for before, lag, kind, index in edges:
            if kind == "linear" and source_implies(model, before, after, lag, index):
                network.add_arc_with_capacity(before, after, hard_capacity)
    for clock, var in enumerate(model.variables):
        if hint[clock] == var.domain[0]:
            network.add_arc_with_capacity(source, clock, hard_capacity)
    require(network.solve(source, goal) == network.OPTIMAL, "failed to find VALU path cut")
    partition = set(network.get_source_side_min_cut())
    cut = {(before, after) for before, after in order_arcs if before in partition and after not in partition}
    require(len(cut) == network.optimal_flow(), "minimum cut used a hard edge")
    require(path(model, hint, goal, excluded=cut) is None, "minimum cut did not disconnect")
    return cut


def verify(model, hint, goal, start, arcs):
    clock = start
    bound = model.variables[start].domain[0]
    comparisons = []
    for before, after, lag, kind, index in arcs:
        require(before == clock, "disconnected path")
        if kind == "cumul_valu":
            require(lag == 1, "unexpected comparison")
            comparisons.append((before, after))
        else:
            require(kind == "linear" and source_implies(model, before, after, lag, index), "unproved source arc")
        require(hint[after] - hint[before] == lag, "path does not fit incumbent")
        clock = after
        bound += lag
    require(clock == goal and bound == hint[goal], "wrong objective bound")
    require(len(set(comparisons)) == len(comparisons), "duplicate comparisons")
    return bound, comparisons


def add_cut(model, goal, horizon, comparisons):
    """Project exactly the original solutions, since the disjunction is implied."""
    indicators = []
    for before, after in comparisons:
        index = len(model.variables)
        model.variables.add(name=f"order_released_{before}_{after}", domain=[0, 1])
        model.constraints.add(enforcement_literal=[index]).linear.CopyFrom(
            cp_model_pb2.LinearConstraintProto(vars=[after, before], coeffs=[1, -1], domain=[-(1 << 63), 0])
        )
        indicators.append(index)
    after_horizon = len(model.variables)
    model.variables.add(name="order_cut_after_horizon", domain=[0, 1])
    model.constraints.add(enforcement_literal=[after_horizon]).linear.CopyFrom(
        cp_model_pb2.LinearConstraintProto(vars=[goal], coeffs=[1], domain=[horizon + 1, (1 << 63) - 1])
    )
    model.constraints.add().bool_or.literals.extend([after_horizon, *indicators])
    return after_horizon, indicators


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    raw = read_model(args.source)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(model)
    verify_assignment(model, hint)
    goal = makespan_objective(model)
    start, arcs = path(model, hint, goal)
    bound, comparisons = verify(model, hint, goal, start, arcs)
    cut = minimum_order_cut(model, hint, goal)
    calendar_breaks = {}
    alternative_paths = {}
    single_comparison_exclusion = {}
    for size in CALENDAR_DIGESTS:
        changed = read_calendar(
            args.source.with_name(f"joint-flow-calendar-{size}.json"), size, sha256(raw).hexdigest()
        )
        released = [
            (before, after)
            for before, after in comparisons
            if changed.get(after, hint[after]) <= changed.get(before, hint[before])
        ]
        calendar_breaks[size] = [
            [model.variables[before].name, model.variables[after].name, hint[before], hint[after]]
            for before, after in released
        ]
        for before, after in released:
            label = f"{model.variables[before].name} < {model.variables[after].name}"
            if label not in single_comparison_exclusion:
                single_comparison_exclusion[label] = path(model, hint, goal, excluded={(before, after)}) is None
        proposed = [changed.get(i, tick) for i, tick in enumerate(hint)]
        other = path(model, hint, goal, proposed)
        if other is None:
            alternative_paths[size] = None
        else:
            alternative_bound, kept_comparisons = verify(model, hint, goal, *other)
            require(
                all(proposed[after] > proposed[before] for before, after in kept_comparisons), "proposed order lost"
            )
            alternative_paths[size] = {"bound": alternative_bound, "comparisons": len(kept_comparisons)}
    print(
        json.dumps(
            {
                "source_sha256": sha256(raw).hexdigest(),
                "start": model.variables[start].name,
                "start_domain_min": model.variables[start].domain[0],
                "source_rows": len(arcs) - len(comparisons),
                "bound_if_all_comparisons_hold": bound,
                "comparisons": len(comparisons),
                "comparisons_released_by_partial_calendars": calendar_breaks,
                "alternative_valu_paths_with_retained_order": alternative_paths,
                "single_comparison_exclusion_disconnects": single_comparison_exclusion,
                "minimum_graph_cut": [
                    [model.variables[a].name, model.variables[b].name, hint[a], hint[b]] for a, b in sorted(cut)
                ],
                "path_sha256": sha256(json.dumps(arcs).encode()).hexdigest(),
            },
            indent=2,
        )
    )
    if args.out:
        after_horizon, indicators = add_cut(model, goal, bound - 1, comparisons)
        extension = {after_horizon: 1, **dict.fromkeys(indicators, 0)}
        model.solution_hint.vars.extend(extension)
        model.solution_hint.values.extend(extension.values())
        verify_assignment(model, hint_values(model))
        with args.out.open("xb") as output:
            output.write(model.SerializeToString())


if __name__ == "__main__":
    main()
