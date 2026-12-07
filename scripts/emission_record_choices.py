"""Materialize jointly chosen record storage and lookup in normal refine."""

import json
from collections import defaultdict
from pathlib import Path

from scripts.emission_memory_choices import without_graph_choices
from solver.count_bounds.record_layouts import propose, recipe_for, verify_shape
from solver.count_bounds.replay import ReplayFailure, simulate_samples
from solver.emission_plan import round_depth
from verification.kernel_dataflow import check


def without_records(options):
    return without_graph_choices(options) | {"packet_records": None}


def control(options):
    return dict(options) if options.get("packet_records") else without_records(options)


def discover(schedule, *, rows, options):
    if options.get("packet_records"):
        from solver.count_bounds.leased_records import propose_existing

        return propose_existing(schedule, options | {"emission_plan": rows})
    proposals = propose(options | {"emission_plan": rows})
    if not proposals:
        return None, {}, {}
    # Candidate depths borrow the same index storage. Model one lease, including
    # its producer and consumer together, instead of combining overlapping cuts.
    depth = min(proposals)
    problem, recipes = proposals[depth]
    return problem, recipes, {"record_depth": depth, "uncompared_depths": sorted(proposals.keys() - {depth})}


def linked_placements(schedule, options, *, allow_values=False):
    """Discover typed packet-record options with a shared displacement at linked gathers."""
    from solver.count_bounds.linked_packet_placement import offers

    shape = schedule["run_options"]
    records = options.get("packet_records")
    if not records or records != shape.get("packet_records"):
        raise ValueError("source and caller must describe the same packet records")
    return offers(schedule, records, (1 << shape["forest_height"]) - 1, shape["batch_size"], allow_values=allow_values)


def candidate(cover, recipes, source, options):
    recipe = recipe_for(cover, recipes)
    records = recipe["packet_records"]
    if "overrides" in recipe:
        return options | recipe["overrides"] | {"packet_records": records}, records
    if records == (options.get("packet_records") or []):
        return options, records
    return control(options) | {"packet_records": records or None}, records


def verify_lookup_edges(schedule, choices):
    """Check that a claimed anchor is the actual addend for each lane address."""
    targets = {r["depth"]: r for r in choices if r.get("lookup") == "anchor"}
    relative = {r["depth"]: r for r in choices if r.get("bilinear")}
    if not targets and not relative:
        return
    sources = {
        r["anchor"]["target_depth"]: r["anchor"]["field"] + (8 - len(r["fields"]) - 1 if r.get("lookbehind") else 0)
        for r in choices
        if r.get("anchor")
    }
    definitions, loads = {}, defaultdict(list)
    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    lanes = schedule["vector_group_lanes"]
    rounds, groups = schedule["run_options"]["rounds"], schedule["run_options"]["batch_size"] // 8
    for op in ops.values():
        if dest := op.get("dest"):
            definitions[dest] = op
        region = op.get("region") or {}
        if op["opcode"] == "vload" and region.get("kind", "").startswith("tree_access:"):
            # Native SSA emits these reads in original lane order. Issue-time
            # order can differ and isn't used here.
            loads[region.get("round"), region.get("depth"), region.get("group")].append(op)

    def input_id(op, index):
        srcs = op.get("srcs", ())
        return srcs[index].get("VReg", {}).get("id") if index < len(srcs) else None

    def lane_id(group, index):
        group_lanes = lanes.get(group, ())
        return group_lanes[index] if index < len(group_lanes) else None

    def uses_anchor(load, prior, field, lane):
        predecessors = load.get("dep_ids", ())
        if len(predecessors) != 1:
            return False
        fma = ops.get(predecessors[0], {})
        if fma.get("opcode") != "multiply_add":
            return False
        address = lane_id((fma.get("dest") or "")[1:-2], lane)
        source = lane_id((prior.get("dest") or "")[1:-2], field)
        anchor = lane_id(str(input_id(fma, 2)), lane)
        addend = definitions.get(f"v{anchor}_s", {})
        return (
            address is not None
            and address == input_id(load, 0)
            and source is not None
            and addend.get("opcode") == "+"
            and addend.get("dep_ids") == [prior["id"]]
            and source == input_id(addend, 0)
            and input_id(addend, 1) == 0
        )

    def address_pack(reads):
        if len(reads) != 8:
            return None
        parents = {tuple(op["dep_ids"]) for op in reads}
        if len(parents) != 1 or len(next(iter(parents))) != 1:
            return None
        writer = ops.get(next(iter(parents))[0], {})
        if writer.get("opcode") != "multiply_add" or not (writer.get("dest") or "").endswith("_v"):
            return None
        lane_ids = lanes.get(writer["dest"][1:-2], ())
        if len(lane_ids) != 8 or len(set(lane_ids)) != 8 or any(type(n) is not int for n in lane_ids):
            return None
        if len(writer["srcs"]) != 3 or any(src.get("VReg", {}).get("width") != "vector" for src in writer["srcs"]):
            return None
        if any(
            op["srcs"] != [{"VReg": {"id": lane, "width": "scalar"}}] or not (op.get("dest") or "").endswith("_v")
            for op, lane in zip(reads, lane_ids, strict=True)
        ):
            return None
        return writer

    height = schedule["run_options"]["forest_height"]
    for rnd in range(rounds - 1):
        depth = round_depth(rnd, height)
        if depth in relative:
            for group in relative[depth].get("users") or range(groups):
                earlier = address_pack(loads[rnd - 2, depth - 2, group])
                current = address_pack(loads[rnd, depth, group])
                if earlier is None or current is None or f"v{input_id(current, 2)}_v" != earlier["dest"]:
                    raise ReplayFailure(f"round {rnd} group {group}: relative lookup lost its parent cursor")
        if depth not in targets:
            continue
        target = targets[depth]
        for group in target.get("anchor_users") or target.get("users") or range(groups):
            prior = loads[rnd - 2, depth - 2, group]
            current = loads[rnd, depth, group]
            if (
                len(prior) != 8
                or len(current) != 8
                or any(
                    not uses_anchor(load, prev, sources[depth], lane)
                    for lane, (load, prev) in enumerate(zip(current, prior))
                )
            ):
                raise ReplayFailure(f"round {rnd} group {group}: selected anchor field is absent from the lookup")


def verify(schedule, source, choices, instrs, ctx, options):
    materialized = json.loads(Path(schedule).read_text())
    from solver.count_bounds.stored_child_records import has_stored_child

    if (materialized["run_options"].get("packet_records") or []) != choices:
        raise ReplayFailure("materialized record plan differs from the typed provider cover")
    verify_shape(materialized, choices)
    verify_lookup_edges(materialized, choices)
    if len(choices) >= 3 and choices[1].get("bilinear") and source is None:
        raise ReplayFailure("reindexed successor verification requires the source graph")
    if (
        source is not None
        and (old := source["run_options"].get("packet_records"))
        and old != choices
        and any(r.get("bilinear") for r in choices)
    ):
        from solver.count_bounds.leased_records import derive, verify_payload, verify_replacement
        from solver.count_bounds.record_region import place_relative_records

        from solver.count_bounds.stored_child_records import prepare, verify as verify_stored_child

        if has_stored_child(old):
            expected, _, facts = prepare(source, source["run_options"])
            if expected != choices:
                raise ReplayFailure("rebuilt stored-child lease differs from the verified relocation")
            verify_stored_child(source, materialized, old, choices, facts)
        else:
            expected, _, edges = derive(source, source["run_options"])
            if expected != choices:
                raise ReplayFailure("rebuilt lease differs from the verified relocation")
            region = place_relative_records(1 << old[0]["depth"], 3, 3, source["run_options"]["batch_size"])
            verify_payload(source, materialized, old, region)
            verify_replacement(materialized, choices, edges)
    report = check(instrs, materialized)
    if not report.ok:
        raise ReplayFailure(report.findings[0].message)
    if has_stored_child(choices) and choices[2].get("tree_resident") is not None:
        from solver.memory_contract import MemoryContract, run_and_check
        from solver.memory_contract.benchmark import observe_indices, shape

        contract = MemoryContract.parse(materialized["run_options"]["memory_contract"])
        contract = observe_indices(contract, options.get("values_only", True))
        result = run_and_check(instrs, contract, shape=shape(ctx.forest_height, 8 * ctx.n_groups, ctx.rounds))
        if not result["ok"]:
            raise ReplayFailure(result["violations"][0])
        return result | {"cycles": materialized["total_cycles"], "score_kind": "native_straight_line_schedule"}
    return simulate_samples(
        {
            "instrs": instrs,
            "forest_height": ctx.forest_height,
            "batch_size": 8 * ctx.n_groups,
            "rounds": ctx.rounds,
            "values_only": options.get("values_only", True),
        }
    )
