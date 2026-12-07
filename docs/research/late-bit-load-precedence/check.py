"""Verify the late-bit LOAD bound from eight two-issue FLOW witnesses."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
import gzip
import json

from ortools.sat import cp_model_pb2 as pb


MIN, MAX = -(1 << 63), (1 << 63) - 1
SOURCES = {
    "raw": "57ccb03aa86f8e9bc54a1c01c750bf53a8d22c79f0b379bfa022b58a6f071c0f",
    "open": "1aa1e9182d565dd1fcab712c06bdfb73f177169c1d4c13b29c92fd68923f315c",
}


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def differences(model):
    """Retain only necessary unary and difference sides of active source rows."""
    zero = len(model.variables)
    cases = defaultdict(list)
    for i, v in enumerate(model.variables):
        cases[()].extend(((zero, i, v.domain[0]), (i, zero, -v.domain[-1])))
    for row in model.constraints:
        edges = cases[tuple(row.enforcement_literal)]
        if row.HasField("linear"):
            expr = row.linear
            if len(expr.vars) == 1 and list(expr.coeffs) == [1]:
                before, after = zero, expr.vars[0]
            elif len(expr.vars) == 2 and sorted(expr.coeffs) == [-1, 1]:
                before, after = expr.vars if expr.coeffs[0] == -1 else reversed(expr.vars)
            else:
                continue
            if expr.domain[0] != MIN:
                edges.append((before, after, expr.domain[0]))
            if expr.domain[-1] != MAX:
                edges.append((after, before, -expr.domain[-1]))
        elif row.HasField("lin_max"):
            target = row.lin_max.target
            if list(target.coeffs) != [1]:
                continue
            for expr in row.lin_max.exprs:
                if list(expr.coeffs) == [1]:
                    edges.append((expr.vars[0], target.vars[0], expr.offset - target.offset))
                elif not expr.vars:
                    edges.append((zero, target.vars[0], expr.offset - target.offset))
    return cases


def close(size, edges, start):
    """Longest-path lower bounds from a single clock with relative coordinate zero."""
    dates = {start: 0}
    for _ in range(size):
        changed = False
        for before, after, lag in edges:
            if before in dates and (after not in dates or dates[before] + lag > dates[after]):
                dates[after] = dates[before] + lag
                changed = True
        if not changed:
            return dates
    raise ValueError("positive cycle in the checked difference system")


def jobs(model, name):
    rows = [row for row in model.constraints if row.name == name]
    check(len(rows) == 1 and rows[0].HasField("cumulative") and not rows[0].enforcement_literal, name)
    cumulative = rows[0].cumulative
    check(not cumulative.capacity.vars and cumulative.capacity.offset > 0, "nonconstant capacity")
    starts = {}
    for member, demand in zip(cumulative.intervals, cumulative.demands, strict=True):
        row = model.constraints[member]
        if row.enforcement_literal:
            continue
        interval = row.interval
        check(
            row.HasField("interval")
            and not demand.vars
            and demand.offset == 1
            and list(interval.start.coeffs) == list(interval.end.coeffs) == [1]
            and interval.start.vars == interval.end.vars
            and interval.start.offset == 0
            and interval.end.offset == 1
            and not interval.size.vars
            and interval.size.offset == 1,
            "expected a compulsory unit issue on an unshifted clock",
        )
        (clock,) = interval.start.vars
        check(clock not in starts, "duplicate compulsory clock")
        starts[clock] = member
    return starts, cumulative.capacity.offset


def alternatives(model, expected):
    groups = []
    for row in model.constraints:
        if not row.name.startswith("alt_one_"):
            continue
        check(row.HasField("exactly_one") and not row.enforcement_literal, "unproved exactly-one group")
        a, b = row.exactly_one.literals
        group = len(groups)
        check(
            row.name == f"alt_one_{group}"
            and [model.variables[v].name for v in (a, b)] == [f"alt_{group}_0", f"alt_{group}_1"],
            "unexpected group or signed literal",
        )
        groups.append((a, b))
    check(len(groups) == expected and len({i for group in groups for i in group}) == 2 * expected, "choice groups")
    return groups


def selected_edges(facts, literals):
    return [edge for guards, edges in facts.items() if set(guards) <= literals for edge in edges]


def window_bound(loads, absolute, drain, groups, facts, anchors, zero, goal, threshold):
    dates = {clock: (absolute[clock], drain[clock]) for clock in loads}
    for a, b in groups:
        branches = []
        for active in ({a, ~b}, {~a, b}):
            edges = selected_edges(facts, active) + anchors
            head = close(zero + 1, edges, zero)
            reverse = [(v, u, lag) for u, v, lag in edges]
            tail = close(zero + 1, reverse, goal)
            branches.append((head, tail))
        dates = {
            c: (max(release, min(head[c] for head, _ in branches)), max(finish, min(tail[c] for _, tail in branches)))
            for c, (release, finish) in dates.items()
        }
    return [loads[c] for c, (release, finish) in dates.items() if release >= 37 and finish >= threshold]


def prove(data, name, load_clocks):
    source_sha = sha256(data).hexdigest()
    check(source_sha == SOURCES[name], "unexpected source digest")
    model = pb.CpModelProto.FromString(data)
    zero = len(model.variables)
    (goal,) = model.objective.vars
    check(
        list(model.objective.coeffs) == [1]
        and model.objective.scaling_factor == 1
        and model.objective.offset == 0
        and not model.objective.domain
        and model.variables[goal].name == "makespan",
        "expected source makespan objective",
    )
    loads, capacity = jobs(model, "cumul_load")
    flow, flow_capacity = jobs(model, "cumul_flow")
    check(capacity == 2 and flow_capacity == 1 and len(loads) == 175, "unexpected engine capacity")
    facts = differences(model)
    groups = alternatives(model, 7 if name == "open" else 0)
    edges = facts[()]
    from_zero = close(zero + 1, edges, zero)
    natural = close(zero + 1, [(v, u, lag) for u, v, lag in edges], goal)
    names = {item.name: i for i, item in enumerate(model.variables) if item.name.startswith("c")}
    anchors, evidence = [], []
    for lane in range(8):
        anchor = names[f"c{1228 + lane}"]
        pair = [names[f"c{1236 + lane * 10}"], names[f"c{1241 + lane * 10}"]]
        downstream = close(zero + 1, edges, anchor)
        distances = [downstream.get(clock, MIN) for clock in pair]
        tails = [natural[clock] for clock in pair]
        check(
            len(set(pair)) == 2 and set(pair) <= flow.keys() and min(distances) >= 1 and min(tails) >= 11,
            "FLOW pair is not a verified compulsory suffix",
        )
        row = (anchor, goal, 13)
        anchors.append(row)
        before = close(zero + 1, [(v, u, lag) for u, v, lag in edges], anchor)
        loads_helped = [c for c in loads if natural[c] == 22 and before.get(c, MIN) >= 10]
        check(len(loads_helped) == 2, "expected two late loads on this suffix")
        evidence.append(
            {
                "anchor": model.variables[anchor].name,
                "flow": [model.variables[c].name for c in pair],
                "flow_intervals": [flow[c] for c in pair],
                "flow_distances": distances,
                "flow_tails": tails,
                "load_names": [model.variables[c].name for c in loads_helped],
                "load_distances": [before[c] for c in loads_helped],
            }
        )
    improved = close(zero + 1, [(v, u, lag) for u, v, lag in edges + anchors], goal)
    old_band = window_bound(loads, from_zero, natural, groups, facts, [], zero, goal, 22)
    band = window_bound(loads, from_zero, improved, groups, facts, anchors, zero, goal, 23)
    check(len(band) == 128 and band == old_band, "expected the same 128 LOAD intervals")
    bound = 37 + 23 - 1 + (len(band) + capacity - 1) // capacity

    # A concrete witness for the relaxed model where only the LOAD resource
    # is priced. Every original branch is fixed for this counterexample alone.
    check(
        len(load_clocks) == len(loads)
        and all(type(tick) is int for tick in load_clocks)
        and max(Counter(load_clocks).values()) <= capacity,
        "LOAD witness dates or capacity",
    )
    chosen = {literal for a, b in groups for literal in (a, ~b)}
    fixed = {clock: value for clock, value in zip(loads, load_clocks, strict=True)}
    fixed.update({goal: 122, **{a: 1 for a, _ in groups}, **{b: 0 for _, b in groups}})
    witness_edges = selected_edges(facts, chosen)
    for clock, value in fixed.items():
        witness_edges.extend(((zero, clock, value), (clock, zero, -value)))
    complete = close(zero + 1, witness_edges, zero)
    check(all(complete[c] == value for c, value in fixed.items()), "relaxed witness does not extend")
    check(all(complete[v] >= complete[u] + lag for u, v, lag in witness_edges), "relaxed clock constraint")
    return (
        model,
        anchors,
        {
            "arm": name,
            "source_sha256": source_sha,
            "pairs": evidence,
            "load_capacity": capacity,
            "release": 37,
            "tail": 23,
            "load_intervals": band,
            "bound": bound,
            "relaxed_witness_makespan": complete[goal],
            "relaxed_witness_clock_count": len(complete) - 1,
        },
    )


def write_anchor_model(model, anchors, path):
    augmented = pb.CpModelProto()
    augmented.CopyFrom(model)
    for anchor, end, lag in anchors:
        row = augmented.constraints.add()
        row.name = f"proved_flow_pair_{anchor}"
        row.linear.vars.extend([end, anchor])
        row.linear.coeffs.extend([1, -1])
        row.linear.domain.extend([lag, MAX])
    data = augmented.SerializeToString(deterministic=True)
    with path.open("xb") as output:
        output.write(data)
    return sha256(data).hexdigest()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=SOURCES)
    parser.add_argument("--export-anchors", type=Path)
    args = parser.parse_args()
    export = Path(__file__).resolve().parent
    source = export.parent / "late-bit-affine-join" / f"{args.arm}.pb.gz"
    clocks = json.loads((export / "load-122.json").read_text())
    model, anchors, receipt = prove(gzip.decompress(source.read_bytes()), args.arm, clocks)
    if args.export_anchors:
        receipt["model_with_anchor_rows_sha256"] = write_anchor_model(model, anchors, args.export_anchors)
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
