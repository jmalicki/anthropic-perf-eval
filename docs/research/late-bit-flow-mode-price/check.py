"""Price FLOW mode choices and verify the terminal H123 contraction."""

from argparse import ArgumentParser
import gzip
from hashlib import sha256
import json
from pathlib import Path
from runpy import run_path

from ortools.sat import cp_model_pb2 as pb


STUDY = Path(__file__).resolve().parents[1]
FLOW_RELEASE = 13
FLOW_TAIL = 28
MAX = (1 << 63) - 1
ARCHIVE_SHA = "d8532baf56f42fc58f2cc0b8a77a955cc071427411053e495132b9f1c5791a86"


def flow_jobs(model):
    (row,) = (r for r in model.constraints if r.name == "cumul_flow")
    flow = row.cumulative
    if row.enforcement_literal or flow.capacity.vars or flow.capacity.offset != 1:
        raise ValueError("expected one unconditional FLOW port")
    jobs = {}
    clocks = set()
    for index, demand in zip(flow.intervals, flow.demands, strict=True):
        issue = model.constraints[index]
        event = issue.interval
        if (
            not issue.HasField("interval")
            or demand.vars
            or demand.offset != 1
            or len(event.start.vars) != 1
            or list(event.start.coeffs) != [1]
            or event.start.offset != 0
            or not event.size.offset == 1
            or event.size.vars
            or event.end.vars != event.start.vars
            or event.end.coeffs != event.start.coeffs
            or event.end.offset != 1
        ):
            raise ValueError("expected an unshifted unit FLOW interval")
        (clock,) = event.start.vars
        if index in jobs or clock in clocks:
            raise ValueError("duplicate FLOW charge")
        jobs[index] = clock, frozenset(issue.enforcement_literal)
        clocks.add(clock)
    return jobs


def proof_inputs():
    source = gzip.decompress((STUDY / "late-bit-affine-join/open.pb.gz").read_bytes())
    verifier = STUDY / "late-bit-load-precedence"
    load_checker = run_path(str(verifier / "check.py"))
    load_dates = json.loads((verifier / "load-122.json").read_text())
    model, anchors, receipt = load_checker["prove"](source, "open", load_dates)
    return model, anchors, receipt, load_checker


def pressure_calendar(model, anchors, load_proof, checker):
    differences = checker["differences"](model)
    groups = checker["alternatives"](model, 7)
    flow = flow_jobs(model)
    (goal,) = model.objective.vars
    zero = len(model.variables)

    def dates(known, extras):
        edges = checker["selected_edges"](differences, known) + extras
        for literal in known:
            clock, value = (literal, 1) if literal >= 0 else (~literal, 0)
            edges.extend(((zero, clock, value), (clock, zero, -value)))
        head = checker["close"](zero + 1, edges, zero)
        tail = checker["close"](zero + 1, [(v, u, d) for u, v, d in edges], goal)
        return head, tail

    def charge(known, head, tail):
        return {
            i
            for i, (clock, guards) in flow.items()
            if guards <= known and head[clock] >= FLOW_RELEASE and tail[clock] >= FLOW_TAIL
        }

    base = charge(set(), *dates(set(), anchors))
    used = base.copy()
    per_group = []
    flat_head, flat_tail = dates(set(), anchors)
    latest = {i: flat_tail[model.constraints[i].interval.start.vars[0]] for i in load_proof["load_intervals"]}
    flow_known = {i: info for i, info in flow.items() if not info[1]}
    for original, alternate in groups:
        old_mode, new_mode = {original, ~alternate}, {~original, alternate}
        old = charge(old_mode, *dates(old_mode, anchors))
        new = charge(new_mode, *dates(new_mode, anchors))
        common = (old & new & flow_known.keys()) - base
        new_only = {i for i in new if flow[i][1] == {alternate}}
        if len(common) != 1 or len(new_only) != 2 or (common | new_only) & used:
            raise ValueError("expected a disjoint common FLOW and two additional alternate FLOWs")
        per_group.append(
            {
                "alternate": alternate,
                "common_interval": next(iter(common)),
                "alternate_intervals": sorted(new_only),
            }
        )
        used |= common | new_only

        branch_a = dates(old_mode, anchors)[1]
        branch_b = dates(new_mode, anchors)[1]
        for i in latest:
            clock = model.constraints[i].interval.start.vars[0]
            latest[i] = max(latest[i], min(branch_a[clock], branch_b[clock]))

    if len(base) != 67 or len(used) != 88:
        raise ValueError("unexpected FLOW cohort")
    intercept = FLOW_RELEASE + FLOW_TAIL - 1 + len(base) + len(groups)

    # At H123 the load proof fills the whole 37..100 window. Exactly 16
    # clocks can occupy its final tick, and load_proof gives their eight
    # disjoint anchors and disjoint compulsory FLOW pairs.
    receipts = load_proof["pairs"]
    names = {v.name: i for i, v in enumerate(model.variables)}
    candidates = {model.constraints[i].interval.start.vars[0] for i, tail in latest.items() if tail <= 23}
    paired_loads = [names[c] for row in receipts for c in row["load_names"]]
    paired_flow = [i for row in receipts for i in row["flow_intervals"]]
    if (
        load_proof["bound"] != 123
        or load_proof["release"] != 37
        or len(latest) != 128
        or min(latest.values()) != 23
        or len(paired_loads) != 16
        or len(set(paired_loads)) != 16
        or set(paired_loads) != candidates
        or len(paired_flow) != 16
        or len(set(paired_flow)) != 16
        or any(min(row["load_distances"]) < 10 for row in receipts)
    ):
        raise ValueError("unexpected tight terminal cohort")
    return {
        "source_sha256": load_proof["source_sha256"],
        "flow_capacity": 1,
        "release": FLOW_RELEASE,
        "finish_lag": FLOW_TAIL,
        "base_intervals": sorted(base),
        "mode_intervals": per_group,
        "makespan_intercept": intercept,
        "alternate_cost": 2,
        "all_alternate_bound": intercept + 2 * len(groups),
        "terminal_groups_h123": receipts,
    }


def terminal_projection(source, anchor_rows, load_proof, pressure, assignment):
    model = pb.CpModelProto()
    model.variables.extend(source.variables)
    kept = {}
    for index, row in enumerate(source.constraints):
        if row.HasField("no_overlap") or (row.HasField("cumulative") and row.name not in {"cumul_load", "cumul_flow"}):
            continue
        kept[index] = len(model.constraints)
        model.constraints.add().CopyFrom(row)
    for row in model.constraints:
        if row.HasField("cumulative"):
            for i, interval in enumerate(row.cumulative.intervals):
                row.cumulative.intervals[i] = kept[interval]

    def linear(vars_, coeffs, lower, upper, guard=()):
        row = model.constraints.add()
        row.enforcement_literal.extend(guard)
        row.linear.vars.extend(vars_)
        row.linear.coeffs.extend(coeffs)
        row.linear.domain.extend((lower, upper))

    names = {var.name: index for index, var in enumerate(model.variables)}
    (goal,) = source.objective.vars
    linear([goal], [1], 123, 123)
    for anchor, end, lag in anchor_rows:
        linear([end, anchor], [1, -1], lag, MAX)
    modes = [group["alternate"] for group in pressure["mode_intervals"]]
    linear([goal, *modes], [1, *([-2] * len(modes))], pressure["makespan_intercept"], MAX)
    states = []
    for pair in pressure["terminal_groups_h123"]:
        label = len(model.variables)
        states.append(label)
        variable = model.variables.add()
        variable.domain.extend((0, 1))
        variable.name = f"terminal_anchor_{pair['anchor']}"
        linear([names[pair["anchor"]]], [1], 110, 110, [label])
        linear([names[f] for f in pair["flow"]], [1, 1], 223, 223, [label])
        for load in pair["load_names"]:
            linear([names[load]], [1], 100, 100, [label])
    row = model.constraints.add()
    row.exactly_one.literals.extend(states)
    for interval in load_proof["load_intervals"]:
        (start,) = source.constraints[interval].interval.start.vars
        linear([start], [1], 37, 100)
    if len(assignment) != len(source.variables) or assignment[goal] != 129:
        raise ValueError("expected the archived complete 129-coordinate original hint")
    model.solution_hint.vars.extend(range(len(assignment)))
    model.solution_hint.values.extend(assignment)
    return model


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--hint-archive", type=Path)
    parser.add_argument("--export-terminal", type=Path)
    args = parser.parse_args()
    if bool(args.export_terminal) != bool(args.hint_archive):
        parser.error("--export-terminal and --hint-archive are required together")
    model, anchor_rows, load_proof, checker = proof_inputs()
    receipt = pressure_calendar(model, anchor_rows, load_proof, checker)
    if args.export_terminal:
        archive = args.hint_archive.read_bytes()
        if sha256(archive).hexdigest() != ARCHIVE_SHA:
            raise ValueError("unexpected 129-hint archive")
        assignment = json.loads(gzip.decompress(archive))["original"]
        projection = terminal_projection(model, anchor_rows, load_proof, receipt, assignment)
        data = projection.SerializeToString(deterministic=True)
        with args.export_terminal.open("xb") as output:
            output.write(data)
        receipt["terminal_projection_sha256"] = sha256(data).hexdigest()
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
