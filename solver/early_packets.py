"""Pre-schedule packet discovery and CP-SAT selection for the greedy compiler."""

from collections import Counter
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from problem import VLEN
from scripts.static_bounds import JOINT, static_makespan_bound
from solver.auto_phases import variant
from solver.count_bounds.record_layouts import verify_shape
from solver.joint_packet_portfolio import covers, place, record_chain_layouts
from solver.ordinary_packet_layout import packet_candidates


def profile(source, options, bias_sites):
    """Price the live SSA once, including setup, dependency windows and the critical path."""
    static = static_makespan_bound(source | {"run_options": json.loads(options["run_options_json"])})
    counts = Counter()
    for op in source["ssa_ops"]:
        if op["opcode"] == "select_choice":
            counts[op["select_fma_vector_ops"]] += 1
        if op["opcode"] == "const_choice":
            counts["const"] += 1
    rows = static["rows"]
    return {
        **{e: rows[e]["work"] for e in ("alu", "valu", "load", "store", "flow")},
        "lanes": rows[JOINT]["work"],
        "endpoint": max(static["bound"], static["critical_path"]),
        "constants": counts["const"],
        "select1": counts[1],
        "select2": counts[2],
        "groups": options["batch_size"] // VLEN,
        "bias_sites": len(bias_sites),
    }


def bands(options):
    import scheduler_rs

    shape = ("forest_height", "n_nodes", "batch_size", "rounds", "values_only", "memory_contract")
    layouts = json.loads(scheduler_rs.ordinary_packet_layouts(*(options[k] for k in shape)))
    for layout, rules, name in packet_candidates(layouts, options["select_choice"]):
        if not layout:
            continue
        for cache in ("bits", "bits-flow"):
            yield name, dict(layout, cached_select=cache, transform=rules or None)


def chains(options, source):
    """Whole record producers with matched readouts and their address consumers."""
    groups = options["batch_size"] // VLEN
    for records, layout in record_chain_layouts(options, source):
        layout = {k: v for k, v in layout.items() if k in options}
        name = "/".join(str(r["depth"]) for r in records)
        name += "/child-first" if records[0]["fields"][0] == 2 else "/root-first"
        readouts = [layout["packet_strided_selects"]]
        if readouts[0]:
            readouts.append(None)
        for readout, carry in product(readouts, (True, False)):
            base = dict(layout, packet_records=records, packet_strided_selects=readout)
            if not carry:
                base.update(packet_address_reuse_prefix=None, deep_pointer_mode="off", deep_pointer_prefix=None)
            # Offer plain and optimized paths. Raw roots and the two-bit
            # transform are independent and can be selected in combination.
            for raw, two_bit in product((0, groups), (False, True)):
                rules = ["coalesce-loads", "pure-cse", "affine-packet-address"]
                if two_bit:
                    rules.append("two-bit-path")
                rules.extend(
                    ["vector-constants", "hash-tail-fold", "header-read", "pointer-increments", "late-pure-cse"]
                )
                yield name, dict(base, raw_root_groups=raw, transform=rules)


def layouts(seed, phase, folder):
    """Enumerate whole alternatives, with the same ordinary source for both families."""
    if phase in (2, "shared"):
        yield from bands(seed)
    if phase in (3, "shared"):
        _, semantic, _ = place(seed, folder, emit_only=True)
        yield from chains(seed, semantic)


def offer(options, phase, folder, report):
    """Emit legal covers from scratch. Only compact costs cross the OR-Tools process boundary."""
    _, original, _ = place(options, folder, emit_only=True)
    yield "original", {}, original, []
    if not options["values_only"] or options["tree_reduce_max_depth"] != 3:
        return
    # The native matcher recognizes a mirrored path-bit source. Use the
    # merged hash and bits-flow family for discovery, retaining the caller
    # as a separate candidate even if the matcher finds nothing.
    packet = dict(index_form="mirrored", select_bit_source="path", cached_select="bits-flow", merge_hash_stages=True)
    seed = variant(options, packet)
    for name, layout in layouts(seed, phase, folder):
        changes = packet | layout
        records = changes.get("packet_records")
        try:
            _, graph, _ = place(variant(options, changes), folder, emit_only=True)
            if records:
                verify_shape(graph, records)
        except ValueError as exc:
            report["refused"].append(dict(name=name, reason=str(exc)))
            continue
        sites = sorted(map(tuple, graph.get("packet_address_full_bias_candidates", ()))) if records else []
        yield name, changes, graph, sites
        if not records:
            continue
        matched = covers(graph)
        for mode in ("b", "c"):
            forms = {f"r{r}.g{g}": mode for (r, g), modes in matched.items() if mode in modes}
            if not forms:
                continue
            alternative = dict(changes, address_forms=forms)
            try:
                _, changed, _ = place(variant(options, alternative), folder, emit_only=True)
                verify_shape(changed, records)
            except ValueError as exc:
                report["refused"].append(dict(name=name, reason=str(exc)))
                continue
            yield name, alternative, changed, sites


def proposals(options, phase, limit, budget):
    report: dict = {"catalogue": [], "refused": [], "shortlist_limit": limit, "budget": budget}
    sites = []
    with TemporaryDirectory(prefix="early-packets-") as scratch:
        for name, changes, graph, eligible in offer(options, phase, Path(scratch), report):
            cost = profile(graph, variant(options, changes), eligible)
            row = dict(name=name, changes=changes, cost=cost)
            if phase == "shared":
                row["family"] = "original" if not changes else "records" if changes.get("packet_records") else "bands"
            report["catalogue"].append(row)
            sites.append(eligible)
    if len(sites) == 1:
        report.update(status="NO_PACKETS", deterministic_time=0.0, proposals=[])
        return [], report
    payload = dict(rows=[row["cost"] for row in report["catalogue"]], limit=limit, budget=budget)
    result = subprocess.run(
        [sys.executable, "-m", "solver.early_choice"],
        cwd=Path(__file__).resolve().parents[1],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(f"early CP-SAT selection failed: {result.stderr}")
    report.update(json.loads(result.stdout))
    trials = []
    for proposal in report["proposals"]:
        i = proposal["index"]
        first_trial = len(trials) + 1  # Trial 0 is the incumbent.
        if i:
            changes = report["catalogue"][i]["changes"]
            trials.append(changes)
            if proposal["full_bias"]:
                biased = dict(changes, packet_address_full_bias_sites=sites[i][: proposal["full_bias"]])
                trials.append(biased)
        if phase == "shared":
            proposal["trial_indices"] = list(range(first_trial, len(trials) + 1)) if i else [0]
    return trials, report
