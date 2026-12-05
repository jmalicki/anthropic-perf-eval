"""Price scratch layout copies for full-width packet writes and demanded selects."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

import ortools
from ortools.sat.python import cp_model

from source import check
from version_check import verify


def case(name, row, width, pointers, child_copies, free_fields, free_clocks, full=False):
    return {
        "name": name,
        "source_group": row["group"] if row else None,
        "width": width,
        "pointers": pointers,
        "child_copies": child_copies,
        "free_fields": free_fields,
        "free_clocks": free_clocks,
        "full_select": full,
    }


def build(config, anchor=None):
    width, fields = config["width"], config["pointers"]
    check(width % 2 == 0 and width >= 4 and 3 + fields <= width, "packet shape differs")
    model = cp_model.CpModel()
    sides = 1 if config["full_select"] else 2
    nblocks = width + 3 * sides + fields + 2
    scratch = nblocks * width
    horizon = 2 * width + 3 + width * (2 + fields) + 4
    equipment = {"load": [], "alu": [], "flow": [], "valu": []}
    limits = {"load": 2, "alu": 12, "flow": 1, "valu": 6}
    placements = {}
    spatial, temporal = [], []
    values = []
    copies = {}

    def allocate(name):
        address = model.new_int_var(0, scratch - width, name)
        placements[name] = address
        return address

    def date(name, engine, tick=None):
        clock = model.new_int_var(0 if tick is None else tick, horizon if tick is None else tick, name)
        equipment[engine].append(model.new_fixed_size_interval_var(clock, 1, name))
        return clock

    def live(name, addr, start, end, presence=None):
        address = model.new_int_var(0, scratch - 1, name + "_address")
        model.add(address == addr)
        duration = model.new_int_var(1, 2 * horizon + 2, name + "_duration")
        if presence is not None:
            x = model.new_optional_fixed_size_interval_var(address, 1, presence, name)
            t = model.new_optional_interval_var(start, duration, end, presence, name)
        else:
            x = model.new_fixed_size_interval_var(address, 1, name)
            t = model.new_interval_var(start, duration, end, name)
        spatial.append(x)
        temporal.append(t)
        values.append((name, address, start, end, presence))

    load_time = [None] * width if config["free_clocks"] else anchor["loads"]
    root_time = [None] * width if config["free_clocks"] else anchor["root_reads"]
    loads = [date(f"load_{i}", "load", t) for i, t in enumerate(load_time)]
    roots = [date(f"root_{i}", "alu", t) for i, t in enumerate(root_time)]
    barrier = date("common_predicate", "valu", None if config["free_clocks"] else anchor["predicate"])
    for issue, root in zip(loads, roots, strict=True):
        model.add(root >= issue + 1)
        model.add(barrier >= root + 1)

    selects = []
    arm_bases = {}
    for side in range(sides):
        t = None if config["free_clocks"] else anchor["child_reads"][side]
        child = date(f"child_select_{side}", "flow", t)
        model.add(child >= barrier + 1)
        selects.append(child)
        for field in (0, 1):
            arm_bases[side, field] = allocate(f"child_{side}_arm_{field}")
        # The VSELECT still writes every lane, including undemanded lanes.
        output = allocate(f"child_{side}_out")
        for lane in range(width):
            live(f"child_output_{side}_{lane}", output + lane, 2 * child + 1, 2 * child + 2)

    pointer_dates = {}
    pointer_bases = []
    if fields:
        pairs = [(0,)] if fields == 1 else [(0, 2), (1, 3)] if fields == 4 else [(0, 1)]
        for j, pair in enumerate(pairs):
            # Source-labelled case retains the first reads just after the
            # original high predicate. The free case allows either order.
            t = None if config["free_clocks"] else anchor["predicate"] + 1 + j
            ptr = date(f"pointer_reader_{j}", "valu" if fields == 1 else "flow", t)
            model.add(ptr >= barrier + 1)
            output = allocate(f"pointer_reader_{j}_out")
            for lane in range(width):
                live(f"pointer_output_{j}_{lane}", output + lane, 2 * ptr + 1, 2 * ptr + 2)
            pointer_dates.update((field, ptr) for field in pair)
        pointer_bases = [allocate(f"pointer_{j}") for j in range(fields)]

    if config["free_fields"]:
        offsets = [model.new_int_var(0, width - 1, f"field_{i}_offset") for i in range(width)]
        model.add_all_different(offsets)
        # Unread padding positions are interchangeable.
        for i in range(3 + fields, width - 1):
            model.add(offsets[i] < offsets[i + 1])
    else:
        offsets = list(range(width))

    for lane in range(width):
        packet = allocate(f"packet_{lane}")
        load = loads[lane]
        first = 2 * load + 1
        side = 0 if sides == 1 else lane % 2
        for field in range(width):
            name = f"word_{lane}_{field}"
            source = packet + offsets[field]
            if field == 2:
                live(name, source, first, 2 * roots[lane] + 1)
                continue
            if field >= 3 + fields:
                live(name, source, first, first + 1)
                continue
            if field < 2:
                read = selects[side]
                target = arm_bases[side, field] + lane
            else:
                read = pointer_dates[field - 3]
                target = pointer_bases[field - 3] + lane
            if field >= 3 or config["child_copies"]:
                present = model.new_bool_var(name + "_copied")
                copy = model.new_int_var(0, horizon, name + "_copy_clock")
                end = model.new_int_var(0, 2 * horizon + 2, name + "_source_end")
                model.add(copy >= load + 1).only_enforce_if(present)
                model.add(copy <= read - 1).only_enforce_if(present)
                model.add(end == 2 * copy + 1).only_enforce_if(present)
                model.add(end == 2 * read + 1).only_enforce_if(~present)
                model.add(source == target).only_enforce_if(~present)
                equipment["alu"].append(model.new_optional_fixed_size_interval_var(copy, 1, present, name))
                live(name, source, first, end)
                live(name + "_copy", target, 2 * copy + 1, 2 * read + 1, present)
                copies[lane, field] = (present, copy)
            else:
                model.add(source == target)
                live(name, source, first, 2 * read + 1)

    minbase = model.new_int_var(0, 0, "lowest_packet_or_view_base")
    model.add_min_equality(minbase, list(placements.values()))
    model.add_no_overlap_2d(spatial, temporal)
    for engine, jobs in equipment.items():
        if jobs:
            model.add_cumulative(jobs, [1] * len(jobs), limits[engine])
    objective = sum(present for present, _ in copies.values())
    if fields and not config["child_copies"] and not config["full_select"]:
        # Adjacent payload bases make coalescing one pointer force its four
        # parity peers to the same raw addresses. Three were clobbered.
        model.add(objective >= width * fields)
    model.minimize(objective)
    return model, placements, copies, offsets, values, loads, roots, selects, pointer_dates


def solve(config, anchor, budget):
    m, bases, copies, offsets, values, loads, roots, selects, reads = build(config, anchor)
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.max_deterministic_time = budget
    p.relative_gap_limit = 0
    p.absolute_gap_limit = 0
    status = solver.solve(m)
    check(status != cp_model.MODEL_INVALID, solver.response_proto.solution_info)
    report = dict(
        config=config,
        status=solver.status_name(status),
        bound=solver.best_objective_bound,
        consumed=solver.response_proto.deterministic_time,
        branches=solver.num_branches,
        budget=budget,
    )
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        val = solver.value
        kept = [[name, val(addr), val(s), val(t)] for name, addr, s, t, guard in values if guard is None or val(guard)]
        for i, (_, addr, start, end) in enumerate(kept):
            check(end > start, "empty interval")
            check(
                not any(addr == x and max(start, before) < min(end, after) for _, x, before, after in kept[:i]),
                "decoded layout aliases a live, different value",
            )
        selected = [[i, j, val(t)] for (i, j), (p, t) in copies.items() if val(p)]
        check(len(selected) == solver.objective_value, "decoded cost differs")
        report.update(
            copies=len(selected),
            child_copies=sum(j < 2 for _, j, _ in selected),
            pointer_copies=sum(j >= 3 for _, j, _ in selected),
            copy_sites=selected,
            bases={name: val(v) for name, v in bases.items()},
            offsets=[x if type(x) is int else val(x) for x in offsets],
            loads=[val(x) for x in loads],
            roots=[val(x) for x in roots],
            selects=[val(x) for x in selects],
            pointer_readers={k: val(v) for k, v in reads.items()},
        )
    verify(report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_geometry", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    row = json.loads(args.source_geometry.read_bytes())["groups"][0]
    results = [
        (case("reduced-four", None, 4, 1, True, True, True), None),
        (case("source-half-one", row, 8, 1, False, False, False), row),
        (case("source-half-four", row, 8, 4, False, False, False), row),
        (case("free-half-one", row, 8, 1, True, True, True), None),
        (case("free-half-four", row, 8, 4, True, True, True), None),
        (case("free-full-one", row, 8, 1, True, True, True, full=True), None),
    ]
    for config, input_row in results:
        result = solve(config, input_row, args.budget)
        print(json.dumps({"ortools": ortools.__version__} | result), flush=True)


if __name__ == "__main__":
    main()
