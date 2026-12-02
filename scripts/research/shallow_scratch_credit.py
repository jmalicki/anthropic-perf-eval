"""Combine certified terminal-packet count deltas and the observed deep setup."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from ortools.sat.python import cp_model

from scripts.research.broadcast_carriers import discover
from scripts.research.compare_d5_setup_loads import compare, retained_tree_loads
from scripts.research.d5_d9_slot_budget import fixed_cut, read
from scripts.research.ssa_slot_cut import CAPACITY, IssuedGraph, work
from solver.count_bounds import affine_constant_views as affine


# Fixed 860-cycle cut from d5_d9_slot_budget.py on the woven guarded arms.
WOVEN_BUDGET = {
    7: dict(alu=1728, valu=274, load=869, store=1684, flow=337, arith=3920),
    8: dict(alu=1738, valu=274, load=872, store=1685, flow=337, arith=3930),
}


def delta(new, old):
    return {key: new[key] - old[key] for key in old}


def add(left, right):
    return {key: left[key] + right[key] for key in left}


def load_cut(prefix):
    kernel, _ = read(Path(f"{prefix}.kernel.json"))
    source, _ = read(Path(f"{prefix}.ssa.json"))
    graph = IssuedGraph(kernel, source)
    return graph, fixed_cut(graph).retained


def constructor_and_consumers(graph, retained, groups):
    keys = set()
    for key in retained:
        tag = graph.region(key)
        group = tag.get("group")
        phase = (graph.model.ssa[graph.owner[key]].get("source_info") or {}).get("phase")
        if tag.get("round") in (14, 15) and phase in {"tree_access", "xor"}:
            if group in groups or (group is None and graph.slots[key][0] in {"vbroadcast", "-"}):
                keys.add(key)
    return work(keys)


def literal_bindings(graph, retained):
    literals = {}
    for key in retained:
        row = graph.model.ssa[graph.owner[key]]
        if row["opcode"] != "const_choice":
            continue
        source = row.get("source_info") or {}
        name = (source.get("round"), source.get("group"), source.get("phase"), row["srcs"][0]["Imm"])
        if name in literals:
            raise ValueError(f"ambiguous literal identity at {name}")
        literals[name] = key
    return literals


def woven_touched(graph, recipe_path):
    """Identify original slots whose instructions or operands weaving changes."""
    source = graph.model.sched
    kernel = {"instrs": graph.model.instrs}
    facts, pool = affine.families(source)
    pairs = max(pool.values(), key=len)
    substitutions, removed = affine.cut(facts, pairs, affine.fixed_slots(source, kernel["instrs"]), kernel["instrs"])
    striped, receipt = affine.materialize(kernel, source, recipe=json.loads(recipe_path.read_bytes()))
    if receipt["additional_bundles"]:
        raise ValueError("the source slot map needs a zero-gap woven constructor")
    ordinal = defaultdict(int)
    originals = {}
    for key in sorted(graph.slots.keys() - removed):
        position = key[:2]
        originals[(*position, ordinal[position])] = key
        ordinal[position] += 1
    affected = removed | substitutions.keys()
    sites, free = discover(striped)
    for site, _ in zip((s for s in sites if s["scalar_eligible"]), free):
        shifted = [(site["pc"], "valu", site["slot"]), site["producer"]]
        shifted.extend(row[0] for row in site["reads"])
        affected.update(originals[key] for key in shifted)
    return affected


def matched_vector_sites(old, base, new, retained, woven_edits):
    """Find identical exterior SSA ops witnessed in both eight-ALU and one-VALU form."""
    sites = []
    available = base - woven_edits
    for owner, old_slots in old.by_owner.items():
        original = old.model.ssa[owner]
        tag = original.get("region") or {}
        if (
            tag.get("kind") != "hash"
            or tag.get("round") not in (0, 1, 2, 3, 4, 11, 12, 13)
            or len(old_slots) != 8
            or any(k[1] != "alu" for k in old_slots)
            or set(old_slots) - available
        ):
            continue
        new_slots = new.by_owner.get(owner, ())
        if len(new_slots) != 1 or new_slots[0][1] != "valu" or new_slots[0] not in retained:
            continue
        current = new.model.ssa[owner]
        identity = "opcode", "engine", "srcs", "dest", "region"
        if any(current[k] != original[k] for k in identity) or original["engine"] != "valu":
            continue
        sites.append(
            {
                "owner": owner,
                "round": tag["round"],
                "group": tag["group"],
                "opcode": original["opcode"],
                "control_slots": old_slots,
                "candidate_slot": new_slots[0],
            }
        )
    return sorted(sites, key=lambda site: site["owner"])


def audit(control, candidate, groups, woven_edits):
    old, base = control
    new, retained = load_cut(candidate)
    actual_delta = delta(work(retained), work(base))
    packet = delta(constructor_and_consumers(new, retained, groups), constructor_and_consumers(old, base, groups))
    old_literals = literal_bindings(old, base)
    new_literals = literal_bindings(new, retained)
    if new_literals.keys() != old_literals.keys():
        raise ValueError("the retained literal definitions changed")
    changed = [
        (name, old_literals[name], new_literals[name])
        for name in sorted(old_literals, key=str)
        if old_literals[name][1] != new_literals[name][1]
    ]
    literals = delta(work(row[2] for row in changed), work(row[1] for row in changed))
    scoped = add(packet, literals)
    if any(actual_delta[k] != scoped[k] for k in ("arith", "flow", "load", "store")):
        raise ValueError(f"unaccounted pooled or non-arithmetic delta: {actual_delta}, {scoped}")
    if any(old_slot in woven_edits for _, old_slot, _ in changed):
        raise ValueError("the literal credit overlaps woven setup edits")
    return {
        "groups": groups,
        "packet": packet,
        "literals": literals,
        "literal_bindings": changed,
        "scoped": scoped,
        "actual_retained_delta": actual_delta,
        "retained": work(retained),
        "matched_vector_sites": matched_vector_sites(old, base, new, retained, woven_edits),
    }


def packet_menu():
    """Uniform leaf lowering with zero-marginal acquisition from staged scalars."""
    options = {"unchanged": dict.fromkeys((*CAPACITY, "arith"), 0)}
    for groups in range(1, 33):
        for fma_leaves in range(13):
            alu = fma_leaves - 24 * groups
            valu = 24 + (1 + fma_leaves) * groups
            options[f"{groups} groups, {fma_leaves} FMA leaves"] = {
                "alu": alu,
                "valu": valu,
                "arith": alu + 8 * valu,
                "load": -8 * groups,
                "store": 0,
                "flow": (18 - fma_leaves) * groups,
            }
    return options


def fit(
    options,
    budget,
    runs,
    target,
    *,
    load_reacquisition=0,
    arithmetic_reacquisition=0,
    flow_reacquisition=0,
    native_sites=None,
):
    """Select one exterior candidate for all observed traces and charge all vector lanes.

    The direct packet menu grants ideal donor packs. The measured mixed choices
    can instead rebind the same native vector sites for all traces, without
    changing any donor arithmetic binding. Both fits omit physical scheduling.
    """
    model = cp_model.CpModel()
    choices = {name: model.new_bool_var(name) for name in options}
    model.add_exactly_one(choices.values())

    def credit(engine):
        return sum(choices[name] * count[engine] for name, count in options.items())

    model.add(-credit("load") >= target + load_reacquisition)
    native_pack_count = 0
    if native_sites is not None:
        bounds = {name: len(sites) for name, sites in native_sites.items()}
        native_pack_count = model.new_int_var(0, max(bounds.values()), "native vector bindings")
        model.add(native_pack_count <= sum(choices[name] * bounds[name] for name in choices))
    donor_packs = []
    for row in runs:
        pack = model.new_int_var(0, row["alu"] // 8, "donor packs")
        donor_packs.append(pack)
        if native_sites is not None:
            model.add(pack == 0)
        vectorized = pack + native_pack_count
        model.add(row["alu"] + credit("alu") + arithmetic_reacquisition - 8 * vectorized <= budget["alu"])
        model.add(row["valu"] + credit("valu") + vectorized <= budget["valu"])
        model.add(row["flow"] + credit("flow") + flow_reacquisition <= budget["flow"])
        model.add(row["store"] + credit("store") <= budget["store"])
    model.minimize(10000 * credit("arith") + 100 * (sum(donor_packs) + native_pack_count) + credit("flow"))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.solve(model)
    result = {"status": solver.status_name(status)}
    if status == cp_model.OPTIMAL:
        (selected,) = (name for name, choice in choices.items() if solver.boolean_value(choice))
        result.update(choice=selected, exterior_delta=options[selected])
        if native_sites is None:
            result["required_donor_alu_packs"] = [solver.value(pack) for pack in donor_packs]
        else:
            count = solver.value(native_pack_count)
            result["native_vector_bindings"] = [site["owner"] for site in native_sites[selected][:count]]
    return result


def setup_overlap(donor, candidate, header):
    original = retained_tree_loads(candidate, header)
    rows = [compare(run, original) for run in donor]
    return [
        {
            "seed": row["seed"],
            "shared_loads": sum(bool(match["covering_native_slots"]) for match in row["original_word_overlaps"]),
            "optimistic_minimum_extra_loads": row.get("minimum_extra_original_tree_loads"),
        }
        for row in rows
    ]


def restore_loads(path, candidate, image, header):
    """Use measured original literal modes to give FLOW back to the three-group provider."""
    from scripts.research.pinned_native_hash_rebinding import restore_load_literals
    from scripts.research.prove_woven_native import proof
    from scripts.research.shallow_scratch_packets import replay

    kernel, _ = read(Path(f"{candidate}.kernel.json"))
    source, _ = read(Path(f"{candidate}.ssa.json"))
    slots = []
    for _, original, current in image["literal_bindings"]:
        if original[1] == "load" and current[1] == "flow":
            tick, engine, index = current
            slots.append((tick, engine, tuple(kernel["instrs"][tick][engine][index])))
    patched = restore_load_literals(kernel["instrs"], slots)
    proof(patched, source, header)
    measurements = replay(patched, header, image["groups"], 16)
    scope = image["scoped"]
    if len(slots) != 3 or scope["arith"] != 208:
        raise ValueError("restored literal variant needs three LOAD forms and two FMA leaves")
    image["post_restore_scope"] = scope | {"load": scope["load"] + len(slots), "flow": scope["flow"] - len(slots)}
    image["restored_literal_loads"] = {"from_flow": slots, "replay": measurements, "bundles": len(patched)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(kernel | {"instrs": patched}) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, required=True, help="895 arm capture prefix")
    parser.add_argument("--two", type=Path, required=True, help="groups 0,1 with alu-first")
    parser.add_argument("--three", type=Path, required=True, help="groups 0,1,2 with alu-first")
    parser.add_argument("--public", type=Path, required=True, help="public 861 --setup-loads report")
    parser.add_argument("--header", type=int, required=True, choices=(7, 8))
    parser.add_argument("--recipes", type=Path, default=Path("docs/studies/native-woven-recipes"))
    parser.add_argument(
        "--restored-kernel", type=Path, help="restore LOAD modes in a two-FMA-leaf three-group candidate"
    )
    args = parser.parse_args()
    donor = json.loads(args.public.read_bytes())["runs"]
    runs = [row["charged_with_setup_candidate"] for row in donor]
    control = load_cut(args.control)
    woven_edits = woven_touched(control[0], args.recipes / f"header-{args.header}.json")
    two = audit(control, args.two, [0, 1], woven_edits)
    three = audit(control, args.three, [0, 1, 2], woven_edits)
    if args.restored_kernel:
        restore_loads(args.restored_kernel, args.three, three, args.header)
    budget = WOVEN_BUDGET[args.header]
    images = {str(args.two): two, str(args.three): three}
    for name, image in images.items():
        image["setup_overlap"] = setup_overlap(donor, Path(name), args.header)
    models = {
        "scratch_only": (packet_menu(), {}),
        "staged_reload": (packet_menu(), {"load_reacquisition": 3}),
        "fresh_tree": (
            packet_menu(),
            {"load_reacquisition": 3, "arithmetic_reacquisition": 26, "flow_reacquisition": 1},
        ),
        "materialized_with_startup_const_lowering": (
            {name: image.get("post_restore_scope", image["scoped"]) for name, image in images.items()},
            {"native_sites": {name: image["matched_vector_sites"] for name, image in images.items()}},
        ),
    }
    result = {
        "header": args.header,
        "woven_budget": budget,
        "audit": images,
        "count_relaxations": {
            name: {target: fit(options, budget, runs, target, **acquisition) for target in (18, 19, 26, 27, 28, 29)}
            for name, (options, acquisition) in models.items()
        },
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
