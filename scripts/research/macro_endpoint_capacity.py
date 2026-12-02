"""Project mandatory path work onto small counted endpoint windows."""

import argparse
import gzip
import hashlib
import json
from collections import defaultdict, deque
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from upstream.tests import frozen_problem as frozen

SLOT_LIMITS = frozen.SLOT_LIMITS
VLEN = frozen.VLEN

WIDTH = SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]
LANES = {"alu": 1, "valu": VLEN}


def path_edges(parents, selected):
    """Keep scratch RAW only, excluding load reads of memory versions."""
    return {
        (src[:3], dst[:3])
        for dst, uses in parents.items()
        if dst[:3] in selected
        for src in uses
        if src[:3] in selected and src[1] != "store" and src[0] < dst[0]
    }


def depths(engines, edges):
    """Return longest edge distance from either end of a mandatory issue DAG."""
    prev = {node: [] for node in engines}
    nxt = {node: [] for node in engines}
    for src, dst in edges:
        prev[dst].append(src)
        nxt[src].append(dst)
    incoming = {node: len(uses) for node, uses in prev.items()}
    ready = deque(node for node, count in incoming.items() if count == 0)
    order = []
    head = dict.fromkeys(engines, 0)
    while ready:
        node = ready.popleft()
        order.append(node)
        for child in nxt[node]:
            head[child] = max(head[child], head[node] + 1)
            incoming[child] -= 1
            if not incoming[child]:
                ready.append(child)
    if len(order) != len(engines):
        raise ValueError("strict edges contain a cycle")
    tail = {}
    for node in reversed(order):
        tail[node] = max((tail[child] + 1 for child in nxt[node]), default=0)
    return head, tail


def projected_max(engines, edges, distance, window, *, terminal, timeout=10):
    """Bound pooled modeled arithmetic, relaxing all outside-window resources."""
    if window == 1:
        return min(WIDTH, sum(LANES.get(engines[n], 0) for n in engines if distance[n] == 0))

    # Independent eligible leaves can fill the whole reverse projection.
    if terminal and all(
        sum(engines[n] == engine and distance[n] == 0 for n in engines) >= window * SLOT_LIMITS[engine]
        for engine in LANES
    ):
        return WIDTH * window

    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    tick, interior, uses = {}, {}, defaultdict(list)
    for node, engine in engines.items():
        if distance[node] >= window:
            continue
        tick[node] = model.new_int_var(distance[node], window, "tick")
        outside = model.new_bool_var("outside")
        model.add(tick[node] == window).only_enforce_if(outside)
        interior[node] = ~outside
        options = [outside]
        weight = LANES.get(engine, 1)
        resource = "arithmetic" if engine in LANES else engine
        for cycle in range(distance[node], window):
            use = model.new_bool_var("issue")
            model.add(tick[node] == cycle).only_enforce_if(use)
            if engine != "free":
                uses[cycle, resource].append(weight * use)
            options.append(use)
        model.add_exactly_one(options)
    for src, dst in edges:
        earlier, later = (dst, src) if terminal else (src, dst)
        if later in interior:
            # Distance pruning implies earlier is also eligible.
            model.add(tick[earlier] < tick[later]).only_enforce_if(interior[later])
    for (_, resource), items in uses.items():
        limit = WIDTH if resource == "arithmetic" else SLOT_LIMITS[resource]
        model.add(sum(items) <= limit)
    model.maximize(sum(term for (_, resource), items in uses.items() if resource == "arithmetic" for term in items))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = timeout
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return WIDTH * window
    return min(WIDTH * window, int(solver.best_objective_bound))


def inspect(engines, edges, windows=4, *, timeout=10):
    head, tail = depths(engines, edges)
    recognized = sum(LANES.get(engine, 0) for engine in engines.values())
    report = {
        "modeled_arithmetic": recognized,
        "start_eligible_arithmetic": sum(LANES.get(engines[n], 0) for n in head if head[n] == 0),
        "end_eligible_arithmetic": sum(LANES.get(engines[n], 0) for n in tail if tail[n] == 0),
        "strict_successor_arithmetic": sum(LANES.get(engines[n], 0) for n in tail if tail[n] > 0),
    }
    for name, distance in (("prefix", head), ("suffix", tail)):
        report[name] = [
            {
                "bundles": window,
                "modeled_max_upper_bound": projected_max(
                    engines, edges, distance, window, terminal=name == "suffix", timeout=timeout
                ),
            }
            for window in range(1, windows + 1)
        ]
    return report


def compare(report, *, cycles, opaque=0):
    """Use opaque lanes optimistically once across a disjoint prefix/suffix pair."""
    if cycles < 1 or opaque < 0:
        raise ValueError("invalid cycle budget or opaque arithmetic")
    start = [{"bundles": 0, "modeled_max_upper_bound": 0}, *report["prefix"]]
    end = [{"bundles": 0, "modeled_max_upper_bound": 0}, *report["suffix"]]
    best = max(
        (
            WIDTH * (a["bundles"] + b["bundles"]) - a["modeled_max_upper_bound"] - b["modeled_max_upper_bound"],
            -a["bundles"],
            -b["bundles"],
        )
        for a in start
        for b in end
        if a["bundles"] + b["bundles"] <= cycles
    )
    idle, prefix, suffix = best
    modeled = report["modeled_arithmetic"]
    return {
        "cycles": cycles,
        "opaque_arithmetic": opaque,
        "prefix_bundles": -prefix,
        "suffix_bundles": -suffix,
        "idle_lower_bound": max(0, idle - opaque),
        "arithmetic_slack": WIDTH * cycles - modeled - opaque,
        "necessary_extra_lanes": max(0, modeled + max(opaque, idle) - WIDTH * cycles),
    }


def control_graph(code, score, seed, header):
    """Verify one full run and extract its scratch RAW graph on counted time."""
    from random import Random

    rng = Random(seed)
    tree = frozen.Tree(10, [rng.randrange(1 << 30) for _ in range((1 << 11) - 1)])
    inputs = frozen.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
    build = frozen.build_mem_image
    if header == 8:
        from problem import build_mem_image as build
    memory = build(tree, inputs)
    reference = list(frozen.reference_kernel2(memory.copy(), {}))[-1]
    start = memory[6]
    engines, edges, version = {}, set(), {}

    class Capture(frozen.Machine):
        def step(self, bundle, core):
            pending = {}
            for engine, slots in bundle.items():
                if engine == "debug":
                    continue
                for i, slot in enumerate(slots):
                    ident = (self.cycle, engine, i)
                    engines[ident] = engine
                    writes, reads = slot_effects(engine, slot)
                    if engine == "flow" and slot[0] in {"jump_indirect", "cond_jump", "cond_jump_rel", "trace_write"}:
                        reads = [(slot[1], 1)]
                    if engine == "flow" and slot[0] == "coreid":
                        writes = [(slot[1], 1)]
                    for beginning, width in reads:
                        for word in range(beginning, beginning + width):
                            if word in version:
                                edges.add((version[word], ident))
                    for beginning, width in writes:
                        for word in range(beginning, beginning + width):
                            pending[word] = ident
            super().step(bundle, core)
            version.update(pending)

    machine = Capture(memory, code, frozen.DebugInfo({}))
    machine.enable_debug = machine.enable_pause = False
    machine.run()
    if machine.cycle != score or machine.mem[start : start + 256] != reference[start : start + 256]:
        raise ValueError("score or final values differ from the reference")
    return engines, edges


MIX = ["prefix012", "prefix34", "wrap11_13", "late14_15"]
ALL_SECTIONS = ["prefix012", "prefix34", "terminal10", "wrap11_13", "late14_15", "final_values"]


def membership(groups, index):
    return {tuple(site) for group in groups if (int(group["mask"], 16) >> index) & 1 for site in group["issues"]}


def mixed_graph(native, donor, row, setup, overlaps, index, literals=None):
    """Assemble the audited issue selection and explicitly relaxed endpoint edges."""
    from scripts.research.whole_tape_ownership import work

    trial = row["trials"][index]
    retired = membership(setup["membership"], index)
    original = set(native.capture["slots"]) - (
        set(map(tuple, row["native_deep_issues"])) | membership(row["membership"]["released_original"], index) | retired
    )
    donated = set(map(tuple, row["public_deep_issues"])) | membership(row["membership"]["required_donor"], index)
    replacements = {
        tuple(match["donor"]): tuple(match["retained_native"]) for match in trial["same_original_tree_vectors"]
    }
    replacements.update(
        {
            (match["donor_slot"][0], "load", match["donor_slot"][1]): tuple(match["covering_native_slots"][0])
            for match in overlaps
            if len(match["covering_native_slots"]) == 1
        }
    )

    def original_windows(ledger):
        windows = defaultdict(dict)
        for token, record in ledger.capture["load_address"].items():
            address, _, _, lane, stored, _ = record
            if stored is None:
                windows[token[:3]][lane] = address - ledger.capture["memory"][4]
        return windows

    native_windows, donor_windows = original_windows(native), original_windows(donor)
    if any(
        len(donor_windows[old]) != VLEN or donor_windows[old] != native_windows[new]
        for old, new in replacements.items()
    ):
        raise ValueError("the raw vector identity failed on this path")
    if not replacements.keys() <= donated or not set(replacements.values()) <= original:
        raise ValueError("a shared raw LOAD is absent from the donor or retained native selection")

    literal = set(map(tuple, setup["literal_binding_reservations"]))
    guard = set(map(tuple, setup["held_control"]))
    if not literal | guard <= original or any(site[1] in LANES for site in literal):
        raise ValueError("literal reservation or retained control is absent")
    # The surviving literal versions stay strict predecessors. Relax their old
    # LOAD/FLOW demand and account for all 14 new ALU slots optimistically.
    engines = {
        **{("native", *site): "free" if site in literal else site[1] for site in original},
        **{("donor", *site): site[1] for site in donated - replacements.keys()},
    }
    edges = {(("native", *src), ("native", *dst)) for src, dst in path_edges(native.parents, original)}
    if literals:
        literal_engines, literal_edges = literals
        if not literal_engines.keys() <= literal:
            raise ValueError("literal lowering has an unreserved issue")
        engines.update({("native", *site): engine for site, engine in literal_engines.items()})
        rebound = {("native", *site) for site in literal_engines if site[0] != 0}
        edges = {(src, dst) for src, dst in edges if dst not in rebound}
        edges.update((("native", *src), ("native", *dst)) for src, dst in literal_edges)
    edges |= {
        (("native", *replacements[src]) if src in replacements else ("donor", *src), ("donor", *dst))
        for src, dst in path_edges(donor.parents, donated)
        if dst not in replacements
    }

    # Add exactly one mandatory C5 XOR per item at each D8/D9 handoff.
    # The tail witness supplies a real predecessor. A resource-free strict
    # counted consumer relaxes its verified parity/packet payload use.
    for rnd in (8, 9):
        for item in range(256):
            tails = {
                site[:3]
                for site in native.capture["tails"][rnd, item]
                if ("tail lazy XOR", rnd, item) in native.capture["signatures"][site]
            }
            if len(tails) != 1 or not tails <= original:
                raise ValueError("the retained native lazy hash tail is absent or ambiguous")
            (tail,) = tails
            restore = ("restore", rnd, item)
            reader = ("restore reader", rnd, item)
            engines[restore], engines[reader] = "alu", "free"
            edges.update({(("native", *tail), restore), (restore, reader)})
    return (
        engines,
        edges,
        {
            "native_arithmetic_after_dce": work(original)["arith"],
            "donor_arithmetic": work(donated)["arith"],
            "dce_arithmetic_credit": work(retired)["arith"],
            "raw_load_donations": len(replacements),
        },
    )


def literal_graph(folder, header):
    """Check the new literal sites and their actual earlier scratch producers."""
    variant = f"{header}-0,1-fma0-alu-first"
    receipt = json.loads((folder / f"credit-final-{header}.json").read_bytes())
    rows = receipt["audit"][f"../captures/{variant}"]["literal_bindings"]
    code = json.loads((folder / "captures" / f"{variant}.kernel.json").read_bytes())["instrs"]
    mapped = {tuple(new): tuple(old) for _, old, new in rows}
    anchors = {(0, "flow", 0), (0, "load", 0)}
    if mapped.keys() & anchors:
        raise ValueError("startup anchor reused")
    mapped.update({site: site for site in anchors})
    versions, incoming = {}, set()
    for tick, bundle in enumerate(code[: 1 + max(site[0] for site in mapped)]):
        pending = {}
        for engine, slots in bundle.items():
            for index, slot in enumerate(slots):
                site = tick, engine, index
                writes, reads = slot_effects(engine, slot)
                if site in mapped:
                    for beg, size in reads:
                        for word in range(beg, beg + size):
                            if word in versions:
                                parent = versions[word]
                                if parent not in mapped:
                                    raise ValueError("literal uses an unidentified register version")
                                incoming.add((mapped[parent], mapped[site]))
                for beg, size in writes:
                    for word in range(beg, beg + size):
                        pending[word] = site
        versions.update(pending)
    engines = {old: site[1] for site, old in mapped.items()}
    if sum(engine == "alu" for engine in engines.values()) != 14:
        raise ValueError("expected 14 new literal ALUs")
    if len({dst for _, dst in incoming if engines[dst] == "alu"}) != 14:
        raise ValueError("a new arithmetic literal lacks a strict startup predecessor")
    return engines, incoming


def mixed_report(code, donor_code, receipt, dce, overlap, *, seeds, sections=MIX, windows=4, literal_dir=None):
    from scripts.research.whole_tape_ownership import observe, site_digest

    def digest(instrs):
        return hashlib.sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest()

    if digest(code) != receipt["woven_sha256"] or digest(donor_code) != receipt["public_sha256"]:
        raise ValueError("ownership receipt and instruction digests differ")
    result = []
    literals = {h: literal_graph(literal_dir, h) for h in (7, 8)} if literal_dir else {}
    for seed in seeds:
        donor = observe(donor_code, 861, seed)
        for header in (7, 8):
            native = observe(code, 895, seed, header)
            row = receipt["trials"][str(seed)][str(header)]
            setup = dce["trials"][str(seed)][str(header)]
            index = next(i for i, trial in enumerate(row["trials"]) if trial["sections"] == sections)
            actual = row["trials"][index]
            if setup["trials"][index]["sections"] != sections:
                raise ValueError("startup DCE membership and main receipt use different trial order")
            for field, digest in (
                ("released_original", "released_sha256"),
                ("required_donor", "donor_additional_sha256"),
            ):
                if site_digest(membership(row["membership"][field], index)) != actual[digest]:
                    raise ValueError("ownership site set differs from its digest")
            overlap_rows = overlap[f"861-setup-vs-guard{header}-full"]["comparison"]
            matches = overlap_rows[0]["original_word_overlaps"]
            engines, edges, counts = mixed_graph(native, donor, row, setup, matches, index, literals.get(header))
            report = inspect(engines, edges, windows, timeout=1)
            assumed_slack = setup["trials"][index]["remaining"]["arith"]
            opaque = 0 if literal_dir else 14
            if WIDTH * 860 - report["modeled_arithmetic"] - opaque != assumed_slack:
                raise ValueError("modeled site counts differ from the priced DCE receipt")
            # The concrete immediate-base variant pays five additions.
            # Both operands cannot be initial zeros: each destination is a
            # nonzero absolute Indices address produced from the FLOW base.
            # This keeps all five out of the first bundle. They remain opaque
            # to wider windows and the projected tail.
            late_report = report | {
                "modeled_arithmetic": report["modeled_arithmetic"] + 5,
                "prefix": [
                    span
                    if span["bundles"] == 1
                    else span
                    | {"modeled_max_upper_bound": min(WIDTH * span["bundles"], span["modeled_max_upper_bound"] + 5)}
                    for span in report["prefix"]
                ],
                "suffix": [
                    span
                    | {"modeled_max_upper_bound": min(WIDTH * span["bundles"], span["modeled_max_upper_bound"] + 5)}
                    for span in report["suffix"]
                ],
            }
            result.append(
                {
                    "seed": seed,
                    "header": header,
                    **counts,
                    **report,
                    "pre_dce_slack": assumed_slack - counts["dce_arithmetic_credit"],
                    "with_literal_rebindings": compare(report, cycles=860, opaque=opaque),
                    "with_opaque_late_repair": compare(report, cycles=860, opaque=opaque + 5),
                    "with_immediate_base_late_repair": compare(late_report, cycles=860, opaque=opaque),
                    "load_slack_before_late_repair": setup["trials"][index]["remaining"]["load"],
                }
            )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("score", type=int)
    parser.add_argument("--target", type=int)
    parser.add_argument("--header", type=int, choices=(7, 8), default=7)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--windows", type=int, default=4)
    parser.add_argument("--mix", type=Path, nargs=4, metavar=("DONOR", "OWNERSHIP", "DCE", "OVERLAP"))
    parser.add_argument("--seeds", type=int, nargs="+")
    parser.add_argument("--all-sections", action="store_true")
    parser.add_argument("--literal-dir", type=Path)
    args = parser.parse_args()
    code = json.loads(args.kernel.read_bytes())["instrs"]
    if args.mix:
        donor, ownership, dce, overlap = args.mix
        receipt = json.loads(gzip.decompress(ownership.read_bytes()))
        rows = mixed_report(
            code,
            json.loads(donor.read_bytes())["instrs"],
            receipt,
            json.loads(gzip.decompress(dce.read_bytes())),
            json.loads(overlap.read_bytes()),
            seeds=args.seeds or receipt["seeds"],
            windows=args.windows,
            sections=ALL_SECTIONS if args.all_sections else MIX,
            literal_dir=args.literal_dir,
        )
        print(json.dumps(rows, indent=2))
        return
    engines, edges = control_graph(code, args.score, args.seed, args.header)
    report = inspect(engines, edges, args.windows)
    print(json.dumps(report | {"target": compare(report, cycles=args.target or args.score)}, indent=2))


if __name__ == "__main__":
    main()
