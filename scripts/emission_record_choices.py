"""Materialize jointly chosen record storage and lookup in normal refine."""

import json
from collections import defaultdict
from pathlib import Path

from scripts.emission_memory_choices import without_graph_choices
from solver.count_bounds.record_layouts import propose, recipe_for, verify_shape
from solver.count_bounds.replay import ReplayFailure, simulate
from solver.emission_plan import round_depth
from verification.kernel_dataflow import check


def control(options):
    return without_graph_choices(options) | {"packet_records": None}


def discover(schedule, *, rows, options):
    proposals = propose(options | {"emission_plan": rows})
    if not proposals:
        return None, {}
    # Candidate depths borrow the same index storage. Model one lease, including
    # its producer and consumer together, instead of combining overlapping cuts.
    return proposals[min(proposals)]


def candidate(cover, recipes, source, options):
    records = recipe_for(cover, recipes)["packet_records"]
    if records == (options.get("packet_records") or []):
        return options, records
    return control(options) | {"packet_records": records or None}, records


def verify_lookup_edges(schedule, choices):
    """Check that a claimed anchor is the actual addend for each lane address."""
    targets = {r["depth"] for r in choices if r.get("lookup") == "anchor"}
    if not targets:
        return
    sources = {r["anchor"]["target_depth"]: r["anchor"]["field"] for r in choices if r.get("anchor")}
    definitions, loads = {}, defaultdict(list)
    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    lanes = schedule["vector_group_lanes"]
    rounds, groups = schedule["run_options"]["rounds"], schedule["run_options"]["batch_size"] // 8
    for op in ops.values():
        if dest := op.get("dest"):
            definitions[dest] = op
        region = op.get("region", {})
        if op["opcode"] == "vload" and region.get("kind", "").startswith("tree_access:"):
            loads[region["round"], region["depth"], region["group"]].append(op)

    def uses_anchor(load, prior, field, lane):
        if len(load["dep_ids"]) != 1:
            return False
        fma = ops[load["dep_ids"][0]]
        if fma["opcode"] != "multiply_add":
            return False
        dest = fma["dest"][1:-2]
        addend_group = str(fma["srcs"][2]["VReg"]["id"])
        source_group = prior["dest"][1:-2]
        addend = definitions.get(f"v{lanes[addend_group][lane]}_s") if addend_group in lanes else None
        return (
            dest in lanes and lanes[dest][lane] == load["srcs"][0]["VReg"]["id"]
            and addend is not None and addend["opcode"] == "+"
            and addend["dep_ids"] == [prior["id"]]
            and addend["srcs"][0]["VReg"]["id"] == lanes[source_group][field]
            and addend["srcs"][1]["VReg"]["id"] == 0
        )

    height = schedule["run_options"]["forest_height"]
    for rnd in range(rounds - 1):
        depth = round_depth(rnd, height)
        if depth not in targets:
            continue
        for group in range(groups):
            prior = loads[rnd - 2, depth - 2, group]
            current = loads[rnd, depth, group]
            if len(prior) != 8 or len(current) != 8 or any(
                not uses_anchor(load, prev, sources[depth], lane)
                for lane, (load, prev) in enumerate(zip(current, prior))
            ):
                raise ReplayFailure(f"round {rnd} group {group}: selected anchor field is absent from the lookup")


def verify(schedule, source, choices, instrs, ctx, options):
    materialized = json.loads(Path(schedule).read_text())
    if (materialized["run_options"].get("packet_records") or []) != choices:
        raise ReplayFailure("materialized record plan differs from the typed provider cover")
    verify_shape(materialized, choices)
    verify_lookup_edges(materialized, choices)
    report = check(instrs, materialized)
    if not report.ok:
        raise ReplayFailure(report.findings[0].message)
    return simulate({
        "instrs": instrs, "forest_height": ctx.forest_height, "batch_size": 8 * ctx.n_groups,
        "rounds": ctx.rounds, "values_only": options.get("values_only", True),
    })
