"""Synthesize and replay signed D5 packet layouts with a linear D7 handoff."""

import argparse
import gzip
from itertools import product
import json
from pathlib import Path
import shutil

PLAN = Path("docs/studies/stage1-graded-883-plan.json")


def source_calendar(path):
    from scripts.research.child_select_consumer import Trace, instance

    trace = Trace(path, 123)
    graph = trace.m.g
    batch, groups = 256, 32
    values = 7 + 2047 + batch
    stores = [instance(graph, trace.m.mp[values + 8 * g])[1] for g in range(groups)]
    reads = []
    for lane in range(batch):
        node = trace.node_xor(14, lane)
        if node is None:
            raise ValueError(f"missing D14 root consumer in lane {lane}")
        reads.extend(instance(graph, p)[1] for p, _ in graph.preds[node] if graph.kind[p] == "load")
    if not reads:
        raise ValueError("no directly loaded D14 roots")
    return stores, max(reads)


def propose(stores, last_read, zone, budget, *, digit_flow):
    """Price the D3 late-read fence and native producer costs while placing the tables."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    base_block = model.new_int_var(0, 59, "d3_block")
    base = 8 * base_block
    prefix = model.new_int_var_from_domain(cp_model.Domain.from_values(list(range(8, 128, 8))), "borrowed_d7_records")
    retained = 384 - 3 * prefix
    model.add(base >= retained)
    scales = [model.new_int_var(-240, 240, f"signed_step_{bit}") for bit in range(2)]
    payloads = [model.new_fixed_size_interval_var(base, 32, "d3_payload")]
    last_word = 248 if zone == "all-indices" else 504
    for parent, high, low in product(range(8), range(2), range(2)):
        start = model.new_int_var(0, last_word, f"d5_{parent}_{high}_{low}")
        model.add(start == base + 4 * parent + scales[high] * (low - 2))
        model.add(start >= retained)
        payloads.append(model.new_fixed_size_interval_var(start, 4, f"record_{parent}_{high}_{low}"))
    # The linear D3 and retained D7 storage are both block-aligned. Disjoint
    # payloads therefore also prevent a D5 setup VSTORE from clobbering either
    # table. Full D5 and D3 read widths fit inside the respective regions.
    model.add_no_overlap(payloads)
    if zone in {"all-indices", "d3-indices"}:
        model.add(base + 36 <= 256)
    if zone == "tail":
        model.add(base >= 448)

    fence = model.new_int_var(0, last_read, "d14_value_fence")
    fence_rows = []
    for block in range(60):
        start = block * 8
        readers = [c for g, c in enumerate(stores) if 256 + 8 * g < start + 36 and start < 256 + 8 * (g + 1)]
        fence_rows.append((block, max((last_read - c for c in readers), default=0)))
    model.add_allowed_assignments([base_block, fence], [(block, max(0, cost)) for block, cost in fence_rows])

    producer = model.new_bool_var("digit_flow")
    if digit_flow != "auto":
        model.add(producer == (digit_flow == "on"))
    # Calibrated against a native 16-row split lease with its R14 provider
    # restored. Added backup loads are charged here. Other rematerialized
    # setup constants and detailed issue calendars are measured after build.
    lanes = 52759 - 256 * producer
    flow = 812 + 64 * producer
    load = 1714
    backup_blocks = model.new_int_var(3, 45, "tree_backup_blocks")
    model.add(8 * backup_blocks == 3 * prefix)
    port_floor = model.new_int_var(0, 1024, "calibrated_port_floor")
    model.add(60 * port_floor >= lanes)
    model.add(port_floor >= flow)
    model.add(2 * port_floor >= load + backup_blocks - 6)
    # The seed fence is an ordering proxy, not a lower bound on a rebuilt schedule.
    model.minimize(1024 * fence + 16 * port_floor + backup_blocks)

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    result = {
        "zone": zone,
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "last_d14_load": last_read,
    }
    if status in {cp_model.OPTIMAL, cp_model.FEASIBLE}:
        result.update(
            source_offset=solver.value(base),
            steps=[solver.value(x) for x in scales],
            tree_prefix=solver.value(prefix),
            fence=solver.value(fence),
            digit_flow=bool(solver.value(producer)),
            estimate=solver.value(port_floor),
            objective_bound=solver.best_objective_bound,
        )
    return result


def configure(plan, layout):
    """Keep the native D7/D9 data interface and pay for a stored D7 anchor."""
    offset = layout["source_offset"]
    steps = layout["steps"]
    prefix = layout["tree_prefix"]
    deltas = [s * (b - 2) for s in steps for b in range(2)]
    lease = offset + 36 + max(0, *deltas) > 256
    build = dict(plan["build_options"])
    build["packet_records"] = [
        {"depth": 3, "offset": offset, "fields": [2, 0, 1], "stride": 4, "lease_values": lease},
        {
            "depth": 5,
            "offset": offset + min(deltas),
            "fields": [2, 0, 1],
            "stride": 4,
            "lease_values": lease,
            "anchor": {"field": 3, "target_depth": 7},
            "bilinear": {"strides": steps, "source_offset": offset, "source_stride": 4},
        },
        {
            "depth": 7,
            "offset": 0,
            "fields": [2, 0, 1],
            "lease_values": True,
            "lookup": "anchor",
            "digit_flow": layout["digit_flow"],
            "tree_lease": {"offset": 2047 - 3 * prefix, "first_parent": prefix, "tree_first": True},
        },
    ]
    build["packet_address_reuse_prefix"] = [32 if r == 9 else 0 for r in range(16)]
    build["packet_address_full_bias_sites"] = []
    forms = {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])}
    # InputStorage-backed D3 uses the standalone physical form on the second visit.
    # Index-backed D3 retains the ordinary affine transform, which claims these sites.
    if lease:
        forms.update({f"r14.g{i}": "b" for i in range(32)})
    build["address_forms"] = forms
    return build


def measure(layout, plan, path):
    from scripts.research.greedy_neighbourhood import build_one

    path.mkdir(parents=True, exist_ok=True)
    options = configure(plan, layout)
    row = build_one(plan | options | {"build_options": options}, options, 16, path, "trial", None)
    tape = row.pop("instrs", [])
    if tape:
        row["ports"] = {
            e: sum(len(bundle.get(e, ())) for bundle in tape) for e in ("alu", "valu", "load", "store", "flow")
        }
    if row.get("scheduler_json"):
        schedule = Path(row["scheduler_json"])
        compressed = schedule.with_suffix(".json.gz")
        with schedule.open("rb") as source, gzip.open(compressed, "wb", compresslevel=3) as destination:
            shutil.copyfileobj(source, destination)
        schedule.unlink()
        row["scheduler_json"] = str(compressed)
    row.pop("build_s", None)
    row.pop("options", None)
    return row


def carry_exclusion(stride, budget=100_000):
    """Decide whether the signed product can feed the unchanged affine D7 carry."""
    import z3

    if stride <= 0 or 8 * stride >= 2**32:
        raise ValueError("expected a positive representable D7 stride")
    common, right, left = z3.BitVecs("common right_scaled_step left_scaled_step", 32)
    solver = z3.SolverFor("QF_BV")
    solver.set(rlimit=budget)
    # right and left overapproximate arbitrary products of the carried scale
    # with either chosen R5 step. Fix the new R7 suffix and old R3 parent. The
    # unchanged R7 bias has no dependence on the R5 high/low branch bits.
    for high, low in product(range(2), repeat=2):
        solver.add(common + (left if high else right) * (low - 2) == -4 * stride * (2 * high + low))
    status = solver.check()
    return {"status": str(status), "rlimit": budget}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    search = actions.add_parser("propose")
    search.add_argument("source", type=Path)
    search.add_argument("--zone", choices=("any", "all-indices", "d3-indices", "tail"), default="any")
    search.add_argument("--dtime", type=float, default=2)
    search.add_argument("--digit-flow", choices=("auto", "on", "off"), default="auto")
    replay = actions.add_parser("measure")
    replay.add_argument("layout", type=Path)
    replay.add_argument("--plan", type=Path, default=PLAN)
    replay.add_argument("--out", type=Path, required=True)
    proof = actions.add_parser("prove")
    proof.add_argument("--stride", type=int, default=3)
    args = parser.parse_args()
    if args.action == "propose":
        result = propose(*source_calendar(args.source), args.zone, args.dtime, digit_flow=args.digit_flow)
    elif args.action == "measure":
        result = measure(json.loads(args.layout.read_text()), json.loads(args.plan.read_text()), args.out)
    else:
        result = carry_exclusion(args.stride)
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
