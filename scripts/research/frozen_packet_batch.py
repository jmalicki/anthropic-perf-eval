"""Discover and reinsert donor-derived D3 to D4 packet streams in the public 880 tape."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from random import Random

from ortools.sat.python import cp_model

from scripts.public_kernel_archive import canonical, sha256, verify_program
from scripts.inspect_schedule import slot_effects
from scripts.research.demanded_packet_select import (
    PacketLane,
    lower_packet_vector,
    packet_view_bases,
    verify_splices,
)
from scripts.research.frozen_packet_splice import _full_replay, slot_at
from scripts.research.frozen_region import FrozenRegion
from scripts.research.reduced_exact import BASE, words
from upstream.tests import frozen_problem as machine

WIDTH = machine.VLEN
ENCODING = 0xB55A4F09
BATCH_SIZE = 256


@dataclass(frozen=True)
class LanePattern:
    load: tuple
    xor: tuple
    pointer: int
    state: int
    predicate: int
    root: int
    child: int


@dataclass(frozen=True)
class Stream:
    select: tuple
    lanes: tuple[LanePattern, ...]

    @property
    def refs(self):
        return (self.select, *(lane.load for lane in self.lanes), *(lane.xor for lane in self.lanes))


def structural_streams(tape, index):
    """Find shift-paired child arms sharing one VLOAD and its scalar root XOR."""
    roots = defaultdict(list)
    for ref, (_, reads) in index.effects.items():
        if ref[1] != "alu" or slot_at(tape, ref)[0] != "^":
            continue
        for word in reads:
            load = index.source(word, ref[0])
            if load is None or load[1] != "load":
                continue
            op, dst, *_ = slot_at(tape, load)
            if op == "vload" and dst + 2 == word:
                roots[load].append((ref, word))

    for select in index.effects:
        if select[1] != "flow" or slot_at(tape, select)[0] != "vselect":
            continue
        _, dest, bit, right, left = slot_at(tape, select)
        if right != left + 1:
            continue
        lanes = []
        for offset in range(WIDTH):
            child = dest + offset
            if not index.versions.get((child, select)):
                continue
            load = index.source(left + offset, select[0])
            if load is None or load[1] != "load" or index.source(right + offset, select[0]) != load:
                break
            op, packet, *args = slot_at(tape, load)
            if op != "vload" or packet != left + offset or len(roots[load]) != 1:
                break
            ((xor, root_input),) = roots[load]
            _, root, a, b = slot_at(tape, xor)
            lanes.append(LanePattern(load, xor, args[0], b if a == root_input else a, bit + offset, root, child))
        else:
            if lanes and len({lane.load for lane in lanes}) == len(lanes):
                yield Stream(select, tuple(lanes))


def _fingerprints(tape, streams, cases):
    """Read only the physical entry ports, on seeds independent of replay."""
    probes = defaultdict(set)
    for stream in streams:
        for lane in stream.lanes:
            probes[lane.load[0]].add(lane.pointer)
            probes[lane.xor[0]].add(lane.state)
            probes[stream.select[0]].add(lane.predicate)
    actual = defaultdict(list)
    expected = defaultdict(list)

    class ProbeMachine(machine.Machine):
        def step(self, bundle, core):
            pc = core.pc - 1
            for word in probes.get(pc, ()):
                actual[pc, word].append(core.scratch[word])
            super().step(bundle, core)

    for seed in range(cases):
        rng = Random(f"packet stream discovery {seed}")
        bits = 30 if seed % 2 == 0 else 32
        tree = machine.Tree(10, [rng.getrandbits(bits) for _ in range(2047)])
        inputs = machine.Input([0] * BATCH_SIZE, [rng.getrandbits(bits) for _ in range(BATCH_SIZE)], 16)
        memory = machine.build_mem_image(tree, inputs)
        trace = {}
        for final in machine.reference_kernel2(memory.copy(), trace):
            pass
        run = ProbeMachine(memory, tape, machine.DebugInfo({}))
        run.enable_debug = run.enable_pause = False
        run.run()
        output = memory[6]
        if run.cycle != len(tape) or run.mem[output : output + BATCH_SIZE] != final[output : output + BATCH_SIZE]:
            raise ValueError(f"capture failed the reference traversal on discovery seed {seed}")
        for lane in range(BATCH_SIZE):
            expected[lane].append(
                (
                    29 - 3 * (trace[3, lane, "idx"] - 7),
                    trace[3, lane, "val"] ^ ENCODING,
                    (trace[4, lane, "val"] ^ ENCODING) & 1,
                )
            )

    reference = {tuple(values): lane for lane, values in expected.items()}
    if len(reference) != BATCH_SIZE:
        raise ValueError("discovery fingerprints do not uniquely identify the batch lanes")
    for stream in streams:
        yield (
            stream,
            tuple(
                reference.get(
                    tuple(
                        zip(
                            actual[lane.load[0], lane.pointer],
                            actual[lane.xor[0], lane.state],
                            actual[stream.select[0], lane.predicate],
                            strict=True,
                        )
                    )
                )
                for lane in stream.lanes
            ),
        )


def discover(tape, index, cases):
    streams = list(structural_streams(tape, index))
    matched = {}
    excluded = []
    for stream, lanes in _fingerprints(tape, streams, cases):
        if all(lane is None for lane in lanes):
            excluded.append({"select": stream.select, "status": "OTHER_TRAVERSAL_STAGE"})
            continue
        seed_lane = next(lane for lane in lanes if lane is not None)
        group, parity = seed_lane // WIDTH, seed_lane % 2
        expected = tuple(range(group * WIDTH + parity, (group + 1) * WIDTH, 2))
        if lanes != expected:
            excluded.append(
                {"select": stream.select, "lanes": lanes, "expected": expected, "status": "INCOHERENT_D3_PARITY"}
            )
            continue
        key = group, parity
        if key in matched:
            raise ValueError(f"multiple D3 packet candidates at group/parity {key}")
        matched[key] = stream
    return matched, excluded


def _external_reader(tape, index, word, ref, companions):
    record = {"slot": ref}
    if ref[1] != "flow" or slot_at(tape, ref)[0] != "vselect":
        return record
    _, dest, *args = slot_at(tape, ref)
    record["vselect_operands"] = [
        {"operand": name, "lane": word - base, "result_read": bool(index.versions.get((dest + word - base, ref)))}
        for name, base in zip(("predicate", "true", "false"), args, strict=True)
        if base <= word < base + WIDTH
    ]
    key = companions.get(ref)
    if (
        key is not None
        and record["vselect_operands"]
        and not any(operand["result_read"] for operand in record["vselect_operands"])
    ):
        record["requires_group_parity"] = key
    return record


def bind(tape, index, stream, companions):
    refs = stream.refs
    start, stop = min(ref[0] for ref in refs), max(ref[0] for ref in refs) + 1
    region = index.with_selection(refs, start=start, stop=stop)
    inputs = {(port.word, reader): port for port in region.live_ins() for reader in port.readers}
    outputs = {(port.word, port.producer): port for port in region.live_outs()}
    lanes = []
    seen_outputs = set()
    for lane in stream.lanes:
        reads = ((lane.pointer, lane.load), (lane.state, lane.xor), (lane.predicate, stream.select))
        writes = ((lane.root, lane.xor), (lane.child, stream.select))
        missing = [key for key in reads if key not in inputs] + [key for key in writes if key not in outputs]
        if missing:
            return {"status": "MISSING_BOUNDARY_PORT", "ports": missing}, None
        seen_outputs.update(writes)
        lanes.append(PacketLane(*(inputs[key] for key in reads), *(outputs[key] for key in writes), lane.load))
    extra = sorted(
        (outputs[key] for key in outputs.keys() - seen_outputs), key=lambda port: (port.readers[0], port.word)
    )
    required = set()
    obligations = []
    for port in extra:
        readers = [_external_reader(tape, index, port.word, ref, companions) for ref in port.readers]
        obligations.append({**asdict(port), "physical_readers": readers})
        required.update(reader["requires_group_parity"] for reader in readers if "requires_group_parity" in reader)
    failures = [
        reader for port in obligations for reader in port["physical_readers"] if "requires_group_parity" not in reader
    ]
    if failures:
        return {
            "status": "ADDITIONAL_EXTERIOR_OUTPUT",
            "ports": obligations,
            "first_unpreserved_reader": min(failures, key=lambda reader: reader["slot"]),
        }, None
    return {"status": "BOUND", "conditional_ports": obligations}, (region, lanes, tuple(sorted(required)))


@dataclass
class Offer:
    key: tuple
    region: FrozenRegion
    lanes: list
    form: dict
    code: list
    bases: tuple
    requires: tuple


def _pinned_words(offer):
    for lane in offer.lanes:
        for port in (lane.pointer, lane.state, lane.predicate, lane.root, lane.child):
            yield port.word
    view = offer.form["view"]
    yield from range(view.dest, view.dest + WIDTH)
    yield from range(view.predicate, view.predicate + WIDTH)


def _static_writes(code):
    for pc, engine, slot in code:
        if engine != "load":
            for word in words(slot_effects(engine, slot)[0]):
                yield pc, word


def _joint_layout(index, offers, seconds):
    """Place independently scheduled candidates together, with donor fallbacks.

    All chosen temporaries reserve their whole candidate windows. The joint
    solve keeps each offered root/select calendar fixed. Its objective only
    chooses how many of these conservative offers can be placed together.
    """
    model = cp_model.CpModel()
    chosen = {}
    positions = {}
    ticks, scratch = [], []
    resource_changes = defaultdict(list)
    pin_changes = defaultdict(list)
    failures = {}
    pins = {offer.key: set(_pinned_words(offer)) for offer in offers}
    for offer in offers:
        key = offer.key
        window = offer.region.window
        view = offer.form["view"]
        lo, hi = min(view.offsets), max(view.offsets) + WIDTH
        protected = set().union(
            *(
                pins[other.key]
                for other in offers
                if other.key != key
                and other.region.window.start < window.stop
                and window.start < other.region.window.stop
            )
        )
        bases = [base for base in offer.bases if protected.isdisjoint(range(base + lo, base + hi))]
        if not bases:
            failures[key] = {"status": "NO_JOINT_TEMP_RANGE", "anchors": [window.start, window.stop]}
            continue
        use = model.new_bool_var(f"use:{key}")
        start = model.new_int_var_from_domain(cp_model.Domain.from_values(bases), f"scratch:{key}")
        chosen[key], positions[key] = use, start
        ticks.append(
            model.new_optional_fixed_size_interval_var(
                window.start,
                window.stop - window.start,
                use,
                f"window:{key}",
            )
        )
        scratch.append(model.new_optional_fixed_size_interval_var(start + lo, hi - lo, use, f"temp:{key}"))

        delta = Counter((pc, engine) for pc, engine, _ in offer.code)
        delta.subtract((pc, engine) for pc, engine, _ in offer.region.refs)
        for cell, change in delta.items():
            if change:
                resource_changes[cell].append(change * use)

        static = Counter(_static_writes(offer.code))
        static.subtract((ref[0], word) for ref in offer.region.refs for word in index.effects[ref][0])
        for cell, change in static.items():
            if change:
                pin_changes[cell].append(change * use)

    for offer in offers:
        if offer.key in chosen:
            for companion in offer.requires:
                model.add(chosen[offer.key] <= chosen.get(companion, 0))
    model.add_no_overlap_2d(ticks, scratch)
    for (pc, engine), changes in resource_changes.items():
        model.add(index.issue[pc].get(engine, 0) + sum(changes) <= BASE[engine])
    original_pins = {(ref[0], word) for word in index.writers for ref in index.writers[word]}
    for cell, changes in pin_changes.items():
        model.add(int(cell in original_pins) + sum(changes) <= 1)
    model.maximize(sum(chosen.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(model)
    report = {"status": solver.status_name(status), "simultaneous_offers": len(chosen)}
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return report, {}, failures
    accepted = {key: solver.value(positions[key]) for key, use in chosen.items() if solver.value(use)}
    for key in chosen.keys() - accepted.keys():
        offer = next(offer for offer in offers if offer.key == key)
        unavailable = sorted(set(offer.requires) - chosen.keys())
        failures[key] = (
            {"status": "UNAVAILABLE_COMPANION", "group_parities": unavailable}
            if unavailable
            else {"status": "NOT_SELECTED_IN_JOINT_WITNESS"}
        )
    return report, accepted, failures


def _relocate(offer, arm):
    form = offer.form
    shift = arm - form["select_sources"][1]
    packet_bases = [base + shift for base in form["packet_bases"]]
    sources = [base + shift for base in form["select_sources"]]
    n = len(offer.lanes)
    code = []
    for i, (pc, engine, slot) in enumerate(offer.code):
        if i < n:
            slot = (slot[0], packet_bases[i], slot[2])
        elif i < 2 * n:
            slot = (*slot[:3], slot[3] + shift)
        else:
            slot = (*slot[:3], *sources)
        code.append((pc, engine, slot))
    return {**form, "packet_bases": packet_bases, "select_sources": sources}, code


def _form_record(form):
    return {
        **form,
        **({"view": asdict(form["view"])} if "view" in form else {}),
        **{key: [_form_record(entry) for entry in form[key]] for key in ("views", "rejected_views") if key in form},
    }


def _port_record(lanes):
    return [
        {name: asdict(getattr(lane, name)) for name in ("pointer", "state", "predicate", "root", "child")}
        for lane in lanes
    ]


def study(tape, *, discovery_cases=8, cases=32, seconds=5, joint_seconds=20):
    index = FrozenRegion(tape, (), start=0, stop=len(tape))
    matches, excluded = discover(tape, index, discovery_cases)
    records = {}
    offers = []
    companions = {stream.select: key for key, stream in matches.items()}
    for key, stream in sorted(matches.items()):
        result, bound = bind(tape, index, stream, companions)
        record = records[key] = {"group": key[0], "parity": key[1], "source_select": stream.select}
        if bound is None:
            record["result"] = result
            continue
        region, lanes, requires = bound
        if requires:
            record["requires"] = requires
            record["conditional_ports"] = result["conditional_ports"]
        record["anchors"] = [region.window.start, region.window.stop]
        record["ports"] = _port_record(lanes)
        free = region.outside_scratch(machine.SCRATCH_SIZE)
        form, code = lower_packet_vector(region, lanes, BASE, seconds, free=free)
        if code is None:
            record["result"] = _form_record(form)
            continue
        bases = packet_view_bases(free, form["view"])
        offers.append(Offer(key, region, lanes, form, code, tuple(bases), requires))

    joint, placements, failure = _joint_layout(index, offers, joint_seconds)
    for key, result in failure.items():
        records[key]["result"] = result
    replacements = []
    refs = []
    ownership = Counter()
    active_streams = Counter()
    scratch_reservations = Counter()
    for offer in offers:
        key = offer.key
        if key not in placements:
            records[key].setdefault("result", {"status": "NO_JOINT_WITNESS"})
            continue
        form, code = _relocate(offer, placements[key])
        for pc in range(offer.region.window.start, offer.region.window.stop):
            active_streams[pc] += 1
            scratch_reservations[pc] += WIDTH + max(form["view"].offsets) - min(form["view"].offsets)
        origin = [lane.load for lane in offer.lanes] + [lane.root.producer for lane in offer.lanes]
        origin.append(offer.lanes[0].child.producer)
        for old, (pc, engine, slot) in zip(origin, code, strict=True):
            donor_slot = tuple(slot_at(tape, old))
            ownership["compiler_emitted_operations"] += 1
            ownership["donor_memory_read_issues"] += engine == "load"
            ownership["compiler_scheduled_root_or_select"] += engine != "load"
            ownership["unchanged_opcode"] += slot[0] == donor_slot[0]
            ownership["changed_operands_or_issue"] += slot != donor_slot or pc != old[0]
            ownership["changed_packet_destinations"] += engine == "load" and slot[1] != donor_slot[1]
            ownership["changed_root_or_select_issue"] += engine != "load" and pc != old[0]
        records[key]["result"] = {"status": "ACCEPTED", "witness": _form_record(form)}
        replacements.append((offer.lanes, form, code))
        refs.extend(offer.region.refs)

    splice = None
    proof = None
    replay = None
    splice_digest = None
    if replacements:
        region = index.with_selection(refs, start=min(ref[0] for ref in refs), stop=max(ref[0] for ref in refs) + 1)
        splice, proof = verify_splices(tape, region, replacements, BASE)
        replay = _full_replay(tape, splice, cases)
        splice_digest = sha256(canonical(splice))
    expected = {(group, parity) for group in range(BATCH_SIZE // WIDTH) for parity in range(2)}
    statuses = Counter(record["result"]["status"] for record in records.values())
    full_groups = sum(all((group, parity) in placements for parity in range(2)) for group in range(BATCH_SIZE // WIDTH))
    report = {
        "capture_sha256": sha256(canonical(tape)),
        "scope": "donor-derived D3 to D4 packet consumer",
        "discovery_cases": discovery_cases,
        "structural_streams": len(matches) + len(excluded),
        "excluded_structural_streams": excluded,
        "expected_d3_streams": len(expected),
        "inferred_d3_streams": len(matches),
        "missing_d3_streams": sorted(expected - matches.keys()),
        "local_offers": len(offers),
        "accepted_streams": len(placements),
        "accepted_with_companion": sum(bool(offer.requires) and offer.key in placements for offer in offers),
        "groups_with_both_parities": full_groups,
        "groups_with_one_parity": len(placements) - 2 * full_groups,
        "outcomes": dict(statuses),
        "operation_provenance": dict(ownership),
        "joint": {
            **joint,
            "peak_simultaneous_anchor_windows": max(active_streams.values(), default=0),
            "peak_reserved_packet_scratch_words": max(scratch_reservations.values(), default=0),
        },
        "physical_proof": proof,
        "full_replay": replay,
        "witness_sha256": splice_digest,
        "streams": list(records.values()),
    }
    return report, splice


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--discovery-cases", type=int, default=8)
    parser.add_argument("--cases", type=int, default=32)
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--joint-seconds", type=float, default=20)
    parser.add_argument("--witness", type=Path, help="write the substituted capture to a new local path")
    args = parser.parse_args()
    if min(args.discovery_cases, args.seconds, args.joint_seconds) <= 0 or args.cases < 0:
        parser.error("use positive discovery and solve limits and a nonnegative replay count")
    data = json.loads(args.kernel.read_text())
    spec = json.loads(Path(__file__).with_name("reduced_880_even.json").read_text())
    verify_program(data, {"program_sha256": spec["program_sha256"]})
    report, splice = study(
        data["instrs"],
        discovery_cases=args.discovery_cases,
        cases=args.cases,
        seconds=args.seconds,
        joint_seconds=args.joint_seconds,
    )
    if args.witness is not None and splice is not None:
        with args.witness.open("x") as out:
            json.dump({**data, "instrs": splice}, out, separators=(",", ":"))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
