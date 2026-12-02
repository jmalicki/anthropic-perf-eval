"""Rank optional record users and mixed lookups under one physical table."""

from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.emission_record_choices import control as without_records, verify  # re-use native materialization checks
from solver.count_bounds.providers import Port, Problem, Provider, Setup, Work
from solver.count_bounds.record_layouts import (
    ENGINES,
    _work,
    check_options,
    discover as depths,
    plans,
    unplaced_schedule,
)


def control(options):
    # Release the index array in a parallel graph. The caller keeps the exact
    # seed as its incumbent while measuring this candidate family.
    return without_records(options) | {
        "packet_groups": 0,
        "packet_levels": 2,
        "packet_third_level_groups": None,
        "shallow_packet_groups": [],
        "raw_root_groups": 0,
        "deep_pointer_prefix": None,
        "deep_pointer_mode": "off",
    }


def _group_work(graph):
    ops = defaultdict(list)
    for op in graph["ssa_ops"]:
        source = op.get("source_info") or {}
        group = None if source.get("phase") == "load_data" else source.get("group")
        ops[group].append(op)
    return {group: _work(body) for group, body in ops.items()}


def discover(schedule, *, rows, options):
    check_options(options)
    options = options | {"emission_plan": rows}
    with TemporaryDirectory(prefix="ape-record-groups-") as tmp:
        path = Path(tmp) / "graph.json"
        control_graph = unplaced_schedule(options, (), path)
        groups = control_graph["run_options"]["batch_size"] // 8
        feasible = {}
        for depth in depths(control_graph):
            forms = dict(plans(depth, groups * 8))
            if "anchored/anchor" in forms:
                feasible[depth] = forms
        if not feasible:
            return None, {}, {}
        depth = min(feasible)
        forms = feasible[depth]
        records = forms["anchored/anchor"]
        work = {"native": _group_work(control_graph)}
        for lookup in ("mirrored", "anchor"):
            work[lookup] = _group_work(unplaced_schedule(options, forms[f"anchored/{lookup}"], path))

    ready = Port(f"record-tables:{depth}", "index-memory")
    exported_anchor = Port(f"record-tables:{depth}", "address-per-item")
    layout = Provider("record-tables", (), (ready, exported_anchor), Work(), ("record-setup",))
    overhead = work["native"].get(None, Work())
    extra_setup = Work(
        **{
            engine: max(
                0,
                max(getattr(work[mode].get(None, Work()), engine) for mode in ("mirrored", "anchor"))
                - getattr(overhead, engine),
            )
            for engine in ENGINES
        }
    )
    outputs = tuple(Port(f"hash-input:{group}", "deferred-c5-record-consumer") for group in range(groups))
    choices, baseline, recipes = [layout], [], {}
    inputs = {"native": (), "mirrored": (ready,), "anchor": (ready, exported_anchor)}
    for group, output in enumerate(outputs):
        for lookup, costs in work.items():
            key = f"lookup:{group}:{lookup}"
            choices.append(Provider(key, inputs[lookup], (output,), costs.get(group, Work())))
            recipes[key] = group, lookup
            if lookup == "native":
                baseline.append(key)
    problem = Problem((), outputs, tuple(choices), tuple(baseline), (Setup("record-setup", extra_setup),), overhead)
    scope = {
        "record_depth": depth,
        "uncompared_depths": sorted(feasible.keys() - {depth}),
        "ranking_scope": "group costs estimated from homogeneous native graphs",
        "groups": groups,
    }
    return problem, (records, recipes), scope


def candidate(cover, recipes, source, options):
    records, lookups = recipes
    selections = [lookups[name] for name in cover if name in lookups]
    users = sorted(group for group, mode in selections if mode != "native")
    anchors = sorted(group for group, mode in selections if mode == "anchor")
    records = [entry | {"users": users} for entry in records] if users else []
    if records:
        records[1]["lookup"] = "anchor" if anchors else "mirrored"
        if anchors:
            records[1]["anchor_users"] = anchors
    if records == (options.get("packet_records") or []):
        return options, records
    return control(options) | {"packet_records": records or None}, records
