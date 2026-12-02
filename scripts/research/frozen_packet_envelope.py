"""Reconstruct the frozen public 880 D3 to D4 packet envelope with movable loads."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
import json
from pathlib import Path

from ortools.sat.python import cp_model

from scripts.public_kernel_archive import canonical, sha256, verify_program
from scripts.research.demanded_packet_select import (
    packet_view_bases,
    select_views,
    verify_splices,
    write_safe_select_issues,
)
from scripts.research.frozen_packet_batch import bind, discover
from scripts.research.frozen_packet_splice import _full_replay
from scripts.research.frozen_region import FrozenRegion
from scripts.research.packet_load_windows import Footprints
from scripts.research.reduced_exact import BASE
from upstream.tests.frozen_problem import SCRATCH_SIZE, VLEN
from verification.memory_alias import MemLayout


@dataclass
class Site:
    key: tuple
    region: FrozenRegion
    lanes: list
    requires: tuple


def _anchors(lanes):
    # Releases and exterior deadlines, with no anchor at the first/last donor op.
    return (
        min(lane.pointer.first_issue for lane in lanes),
        max(max(lane.root.last_issue, lane.child.last_issue) for lane in lanes) + 1,
    )


def _collect(tape, index, keys, discovery_cases):
    matches, _ = discover(tape, index, discovery_cases)
    owners = {stream.select: key for key, stream in matches.items()}
    sites = {}
    failures = {}
    for key in sorted(keys if keys is not None else matches):
        if key not in matches:
            failures[key] = {"status": "NO_MATCHING_STREAM"}
            continue
        stream = matches[key]
        record, bound = bind(tape, index, stream, owners)
        if bound is None:
            failures[key] = record
            continue
        _, lanes, requires = bound
        first, stop = _anchors(lanes)
        sites[key] = Site(key, index.with_selection(stream.refs, start=first, stop=stop), lanes, requires)
    while any(set(site.requires) - sites.keys() for site in sites.values()):
        for key, site in list(sites.items()):
            missing = sorted(set(site.requires) - sites.keys())
            if missing:
                failures[key] = {"status": "UNAVAILABLE_COMPANION", "group_parities": missing}
                del sites[key]
    return sites, failures, len(matches)


def load_domain(lane, region, outside, memory):
    """Intersect pointer/version, output-deadline and active issue constraints."""
    first = max(lane.pointer.first_issue, region.window.start)
    last = min(
        lane.pointer.last_issue,
        lane.root.last_issue - 1,
        lane.state.last_issue - 1,
        lane.child.last_issue - 1,
        lane.predicate.last_issue - 1,
        region.window.stop - 2,
    )
    lower, upper = memory.fences(lane.load)
    epoch_first = first if lower is None else max(first, lower.slot[0] + 1)
    epoch_last = last if upper is None else min(last, upper.slot[0])
    span = memory.loads[lane.load].words
    times = tuple(
        pc
        for pc in range(epoch_first, epoch_last + 1)
        if outside.outside[pc - outside.start].get("load", 0) < BASE["load"]
    )
    return {
        "pointer_window": [lane.pointer.first_issue, lane.pointer.last_issue],
        "possible_packet_bases": sorted(memory.loads[lane.load].bases) if span is not None else None,
        "possible_packet_word_bounds": [min(span), max(span)] if span is not None else None,
        "before_memory": [first, last],
        "memory_safe": [epoch_first, epoch_last],
        "previous_may_alias_store": lower.slot if lower else None,
        "next_may_alias_store": upper.slot if upper else None,
        "load_issues": times,
    }


def _may_issue(outside, engine, first, last):
    return [pc for pc in range(first, last + 1) if outside.outside[pc - outside.start].get(engine, 0) < BASE[engine]]


def _ordered_dependencies(model, loads, roots, select, offsets):
    """Full packet WAW and demanded field RAW/WAR for either load order."""
    for i, a in enumerate(offsets):
        for j in range(i + 1, len(offsets)):
            b = offsets[j]
            if abs(a - b) >= VLEN:
                continue
            first = model.new_bool_var(f"packet_order:{loads[i].name}:{loads[j].name}")
            model.add(loads[i] < loads[j]).only_enforce_if(first)
            model.add(loads[j] < loads[i]).only_enforce_if(~first)
            for left, right, order in ((i, j, first), (j, i, ~first)):
                low, high = offsets[right], offsets[right] + VLEN
                origin = offsets[left]
                if any(low <= origin + field < high for field in (0, 1)):
                    model.add(select <= loads[right]).only_enforce_if(order)
                if low <= origin + 2 < high:
                    model.add(roots[left] <= loads[right]).only_enforce_if(order)


def _keep_pin_versions(model, inputs, writes):
    """Carry pin version order across streams and every optional full select view."""
    for word, entries in writes.items():
        for origin, write, _, on in entries:
            for port, read in inputs[word]:
                if port.producer == origin:
                    model.add(read > write).only_enforce_if(on)
                elif port.producer is not None and origin[0] < port.producer[0]:
                    model.add(write < port.producer[0]).only_enforce_if(on)
                else:
                    model.add(write >= read).only_enforce_if(on)
        ordered = sorted(entries, key=lambda entry: entry[0])
        for i, (origin, early, last_read, early_on) in enumerate(ordered):
            for other, late, _, late_on in ordered[i + 1 :]:
                if origin == other:  # Multiple mutually exclusive views of the same instruction.
                    continue
                model.add(late >= early + 1).only_enforce_if([early_on, late_on])
                model.add(late >= last_read).only_enforce_if([early_on, late_on])


def _scope_pins(sites, views):
    result = {}
    for key, site in sites.items():
        pins = {
            getattr(lane, role).word
            for lane in site.lanes
            for role in ("pointer", "state", "predicate", "root", "child")
        }
        for view in views[key]:
            pins.update(range(view.dest, view.dest + VLEN))
            pins.update(range(view.predicate, view.predicate + VLEN))
        result[key] = pins
    return result


def _decide(model, site, outside, memory, views, free, *, hint):
    region, lanes = site.region, site.lanes
    window = region.window
    key = site.key
    domains = [load_domain(lane, region, outside, memory) for lane in lanes]
    if any(not entry["load_issues"] for entry in domains):
        return {"status": "EMPTY_LOAD_DOMAIN", "load_domains": domains}, None
    loads = [
        model.new_int_var_from_domain(cp_model.Domain.from_values(entry["load_issues"]), f"load:{key}:{i}")
        for i, entry in enumerate(domains)
    ]

    roots = []
    for i, lane in enumerate(lanes):
        first = max(window.start, lane.root.first_issue, lane.state.first_issue)
        last = min(window.stop - 1, lane.root.last_issue, lane.state.last_issue)
        times = _may_issue(outside, "alu", first, last)
        if not times:
            return {"status": "EMPTY_ROOT_DOMAIN", "lane": i, "window": [first, last]}, None
        roots.append(model.new_int_var_from_domain(cp_model.Domain.from_values(times), f"root:{key}:{i}"))
        model.add(roots[-1] > loads[i])

    first = max(window.start, *(max(lane.predicate.first_issue, lane.child.first_issue) for lane in lanes))
    last = min(window.stop - 1, *(min(lane.predicate.last_issue, lane.child.last_issue) for lane in lanes))
    times = _may_issue(outside, "flow", first, last)
    if not times:
        return {"status": "EMPTY_SELECT_DOMAIN", "window": [first, last], "load_domains": domains}, None
    select = model.new_int_var(window.start, window.stop - 1, f"select:{key}")
    for load in loads:
        model.add(select > load)

    options = []
    excluded = []
    relative = None
    for j, view in enumerate(views):
        view_times, blocked_word = write_safe_select_issues(region, lanes, view, times)
        bases = packet_view_bases(free, view)
        if not view_times or not bases:
            excluded.append(
                {
                    "view": asdict(view),
                    "blocked_word": blocked_word,
                    "issue_times": view_times,
                    "scratch_bases": len(bases),
                }
            )
            continue
        present = model.new_bool_var(f"view:{key}:{j}")
        model.add_linear_expression_in_domain(select, cp_model.Domain.from_values(view_times)).only_enforce_if(present)
        options.append((view, present, [base + min(view.offsets) for base in bases]))
        relative = tuple(offset - min(view.offsets) for offset in view.offsets)
    if not options:
        return {"status": "NO_LEGAL_VIEW", "excluded": excluded, "load_domains": domains}, None

    model.add_exactly_one(present for _, present, _ in options)
    origins = sorted({base for _, _, bases in options for base in bases})
    origin = model.new_int_var_from_domain(cp_model.Domain.from_values(origins), f"scratch:{key}")
    for _, present, bases in options:
        model.add_linear_expression_in_domain(origin, cp_model.Domain.from_values(bases)).only_enforce_if(present)
    _ordered_dependencies(model, loads, roots, select, relative)
    if hint:
        for lane, load, root in zip(lanes, loads, roots, strict=True):
            model.add_hint(load, lane.load_issue)
            model.add_hint(root, lane.root.producer[0])
        model.add_hint(select, lanes[0].child.producer[0])
    report = {"anchors": [window.start, window.stop], "load_domains": domains, "excluded_views": excluded}
    return report, (loads, roots, select, origin, relative, options)


def solve(tape, index, sites, memory, seconds, *, hint=False):
    if not sites:
        return {"status": "NO_ADMISSIBLE_STREAMS", "donor_timing_hints": hint}, None
    refs = [ref for site in sites.values() for ref in site.region.refs]
    start = min(site.region.window.start for site in sites.values())
    stop = max(site.region.window.stop for site in sites.values())
    region = index.with_selection(refs, start=start, stop=stop)
    model = cp_model.CpModel()
    intervals = defaultdict(list)
    pin_inputs, pin_writes = defaultdict(list), defaultdict(list)
    scratch_windows, scratch_locations = [], []
    views = {
        key: tuple(select_views([lane.predicate.word for lane in site.lanes], [lane.child.word for lane in site.lanes]))
        for key, site in sites.items()
    }
    pins = _scope_pins(sites, views)
    decisions = {}
    reports = {}
    for key, site in sites.items():
        win = site.region.window
        protected = set().union(
            *(
                pins[other]
                for other in sites
                if other != key
                and sites[other].region.window.start < win.stop
                and win.start < sites[other].region.window.stop
            )
        )
        free = set(site.region.outside_scratch(SCRATCH_SIZE)) - protected
        report, decision = _decide(model, site, region.window, memory, views[key], free, hint=hint)
        reports[key] = report
        if decision is None:
            return {"status": "EMPTY_DOMAIN", "stream": key, "detail": report, "donor_timing_hints": hint}, None
        decisions[key] = decision
        loads, roots, select, origin, relative, options = decision
        scratch_windows.append(model.new_fixed_size_interval_var(win.start, win.stop - win.start, f"anchor:{key}"))
        scratch_locations.append(model.new_fixed_size_interval_var(origin, max(relative) + VLEN, f"temp:{key}"))
        for i, (lane, load, root) in enumerate(zip(site.lanes, loads, roots, strict=True)):
            intervals["load"].append(model.new_fixed_size_interval_var(load, 1, f"load_slot:{key}:{i}"))
            intervals["alu"].append(model.new_fixed_size_interval_var(root, 1, f"root_slot:{key}:{i}"))
            for port, read in ((lane.pointer, load), (lane.state, root), (lane.predicate, select)):
                pin_inputs[port.word].append((port, read))
            pin_writes[lane.root.word].append(
                (lane.root.producer, root, max(ref[0] for ref in lane.root.readers), True)
            )
        intervals["flow"].append(model.new_fixed_size_interval_var(select, 1, f"select_slot:{key}"))
        observed = {lane.child.word: max(ref[0] for ref in lane.child.readers) for lane in site.lanes}
        for view, on, _ in options:
            for word in range(view.dest, view.dest + VLEN):
                pin_writes[word].append((site.lanes[0].child.producer, select, observed.get(word, 0), on))
    _keep_pin_versions(model, pin_inputs, pin_writes)
    model.add_no_overlap_2d(scratch_windows, scratch_locations)
    region.window.add_capacity(model, intervals, BASE)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(model)
    result = {
        "status": solver.status_name(status),
        "donor_timing_hints": hint,
        "streams": len(sites),
        "timing_hint_count": len(model.proto.solution_hint.vars),
    }
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return result, None

    replacements = []
    selected = []
    moved_roots = moved_selects = crossed_stores = 0
    for key, site in sites.items():
        loads, roots, select, origin, relative, options = decisions[key]
        (view,) = (view for view, on, _ in options if solver.value(on))
        bases = [solver.value(origin) + offset for offset in relative]
        arm = solver.value(origin) - min(view.offsets)
        tl = [solver.value(load) for load in loads]
        tr = [solver.value(root) for root in roots]
        ts = solver.value(select)
        code = [
            (pc, "load", ("vload", base, lane.pointer.word))
            for pc, base, lane in zip(tl, bases, site.lanes, strict=True)
        ]
        code += [
            (pc, "alu", ("^", lane.root.word, lane.state.word, base + 2))
            for pc, base, lane in zip(tr, bases, site.lanes, strict=True)
        ]
        code.append((ts, "flow", ("vselect", view.dest, view.predicate, arm + 1, arm)))
        form = {"view": view, "packet_bases": bases, "select_sources": [arm + 1, arm]}
        replacements.append((site.lanes, form, code))
        moved_roots += sum(pc != lane.root.producer[0] for pc, lane in zip(tr, site.lanes, strict=True))
        moved_selects += ts != site.lanes[0].child.producer[0]
        touched = [
            tuple(access.slot for access in memory.crossed(lane.load, pc))
            for lane, pc in zip(site.lanes, tl, strict=True)
        ]
        crossed_stores += sum(map(len, touched))
        selected.append(
            {
                "group_parity": key,
                **reports[key],
                "load_issues": tl,
                "root_issues": tr,
                "select_issue": ts,
                "memory_crossings": touched,
                "donor_load_issues": [lane.load_issue for lane in site.lanes],
                "placement": {**form, "view": asdict(view)},
            }
        )
    splice, proof = verify_splices(tape, region, replacements, BASE, load_permitted=memory.permits)
    domains = Counter(len(load["load_issues"]) for site in selected for load in site["load_domains"])
    return {
        **result,
        "physical_proof": proof,
        "moved_roots": moved_roots,
        "moved_selects": moved_selects,
        "crossed_disjoint_store_slots": crossed_stores,
        "load_domain_sizes": dict(domains),
        "witness_sha256": sha256(canonical(splice)),
        "selected": selected,
    }, splice


def require_frozen_880_layout(layout):
    if layout != MemLayout(forest_height=10, batch_size=256, rounds=16):
        raise ValueError("the frozen 880 capture requires height 10, batch size 256 and 16 rounds")


def study(tape, layout, *, keys=None, discovery_cases=8, cases=32, seconds=30, compare_hints=True):
    require_frozen_880_layout(layout)
    index = FrozenRegion(tape, (), start=0, stop=len(tape))
    sites, rejected, inferred = _collect(tape, index, keys, discovery_cases)
    memory = Footprints(tape, layout)
    modes = {}
    witness = None
    for hint in (False, True) if compare_hints else (False,):
        result, splice = solve(tape, index, sites, memory, seconds, hint=hint)
        if splice is not None:
            result["full_replay"] = _full_replay(tape, splice, cases)
        modes["hinted" if hint else "no_hint"] = result
        if not hint:
            witness = splice
    return {
        "capture_sha256": sha256(canonical(tape)),
        "inferred_d3_streams": inferred,
        "admissible_streams": len(sites),
        "address_analysis": {
            "loads": len(memory.loads),
            "stores": len(memory.stores),
            "unknown_loads": sum(access.words is None for access in memory.loads.values()),
            "unknown_stores": sum(access.words is None for access in memory.stores),
        },
        "exclusions": [{"group_parity": key, **record} for key, record in rejected.items()],
        "modes": modes,
    }, witness


def _parse_stream(value):
    try:
        group, parity = map(int, value.split(":"))
    except ValueError as error:
        raise argparse.ArgumentTypeError("use group:parity") from error
    if group < 0 or parity not in (0, 1):
        raise argparse.ArgumentTypeError("use a nonnegative group and parity 0 or 1")
    return group, parity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, required=True)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--stream", action="append", type=_parse_stream, help="select group:parity, repeatable")
    scope.add_argument("--groups", type=int, help="use both parities of the first N groups")
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--cases", type=int, default=32)
    parser.add_argument("--discovery-cases", type=int, default=8)
    parser.add_argument("--no-hint-only", action="store_true")
    parser.add_argument("--witness", type=Path, help="save the no-hint tape to a new local path")
    args = parser.parse_args()
    if min(args.seconds, args.discovery_cases) <= 0 or args.cases < 0:
        parser.error("use positive solve and discovery limits and a nonnegative replay count")
    keys = set(args.stream) if args.stream else None
    if args.groups is not None:
        if not 1 <= args.groups <= 32:
            parser.error("use a group count between 1 and 32")
        keys = {(group, parity) for group in range(args.groups) for parity in range(2)}
    data = json.loads(args.kernel.read_text())
    spec = json.loads(Path(__file__).with_name("reduced_880_even.json").read_text())
    tape = verify_program(data, {"program_sha256": spec["program_sha256"]})
    report, witness = study(
        tape,
        MemLayout.from_metadata(data, require_complete=True),
        keys=keys,
        cases=args.cases,
        discovery_cases=args.discovery_cases,
        seconds=args.seconds,
        compare_hints=not args.no_hint_only,
    )
    if args.witness and witness is not None:
        with args.witness.open("x") as out:
            json.dump({**data, "instrs": witness}, out, separators=(",", ":"))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
