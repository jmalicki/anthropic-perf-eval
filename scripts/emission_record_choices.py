"""Materialize jointly chosen record storage and lookup in normal refine."""

import json
from pathlib import Path

from scripts.emission_memory_choices import without_graph_choices
from solver.count_bounds.record_layouts import propose, recipe_for, verify_shape
from solver.count_bounds.replay import ReplayFailure, simulate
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


def verify(schedule, source, choices, instrs, ctx, options):
    materialized = json.loads(Path(schedule).read_text())
    if (materialized["run_options"].get("packet_records") or []) != choices:
        raise ReplayFailure("materialized record plan differs from the typed provider cover")
    verify_shape(materialized, choices)
    report = check(instrs, materialized)
    if not report.ok:
        raise ReplayFailure(report.findings[0].message)
    return simulate({
        "instrs": instrs, "forest_height": ctx.forest_height, "batch_size": 8 * ctx.n_groups,
        "rounds": ctx.rounds, "values_only": options.get("values_only", True),
    })
