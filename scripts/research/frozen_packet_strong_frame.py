"""Compose the fixed 62-stream packet witness and the frozen7 frame."""

import argparse
from collections import Counter
from dataclasses import dataclass
from itertools import accumulate
import json
from pathlib import Path
from scripts.public_kernel_archive import canonical, sha256, write_new_or_equal
from scripts.research.demanded_packet_select import SelectView, verify_splices
from scripts.research import public_880_frame as frame
from scripts.research.frame_issue_repair import retime_arithmetic
from scripts.research.frozen_packet_envelope import _collect, require_frozen_880_layout
from scripts.research.frozen_region import FrozenRegion
from scripts.research.packet_load_windows import Footprints
from scripts.research.reduced_exact import BASE
from scripts.research.scratch_version_layout import ScratchLayout, allocate, scratch_fields, verify_versions
from verification.memory_alias import MemLayout

PACKET_SHA = "3acccf5b57d59d56fbf359387a99ebcbe7a5c3b86b536b283445b89b20762273"
DONOR_SHA = "40df13783044d0d9f41c58cf749978663383cef8e956a02171d736581c64cfb4"


def audit_packet(donor, metadata, candidate, report, *, include_ownership=False):
    layout = MemLayout.from_metadata(metadata, require_complete=True)
    require_frozen_880_layout(layout)
    if sha256(canonical(donor)) != DONOR_SHA or report["capture_sha256"] != DONOR_SHA:
        raise ValueError("expected the pinned 880 archive")
    mode = report["modes"]["no_hint"]
    if (
        mode["donor_timing_hints"]
        or mode["timing_hint_count"]
        or mode["witness_sha256"] != PACKET_SHA
        or sha256(canonical(candidate)) != PACKET_SHA
    ):
        raise ValueError("expected the no-hint 62-stream packet witness")
    index = FrozenRegion(donor, (), start=0, stop=len(donor))
    sites, _, _ = _collect(donor, index, None, 8)
    selected = {tuple(record["group_parity"]): record for record in mode["selected"]}
    if len(selected) != 62 or sites.keys() != selected.keys():
        raise ValueError("expected the complete 62-stream packet witness")
    memory = Footprints(donor, layout, zero_indices=frame.INITIAL_INDEX_READS)
    refs = [ref for site in sites.values() for ref in site.region.refs]
    region = index.with_selection(
        refs,
        start=min(site.region.window.start for site in sites.values()),
        stop=max(site.region.window.stop for site in sites.values()),
    )
    replacements = []
    crossings = 0
    generated = Counter()
    for key, site in sites.items():
        record = selected[key]
        lanes = site.lanes
        form = dict(record["placement"])
        view = form["view"]
        form["view"] = SelectView(view["dest"], view["predicate"], tuple(view["offsets"]))
        bases = form["packet_bases"]
        code = [
            (pc, "load", ("vload", base, lane.pointer.word))
            for pc, base, lane in zip(record["load_issues"], bases, lanes, strict=True)
        ]
        code += [
            (pc, "alu", ("^", lane.root.word, lane.state.word, base + 2))
            for pc, base, lane in zip(record["root_issues"], bases, lanes, strict=True)
        ]
        code.append(
            (record["select_issue"], "flow", ("vselect", view["dest"], view["predicate"], *form["select_sources"]))
        )
        replacements.append((lanes, form, code))
        generated.update((pc, engine) for pc, engine, _ in code)
        crossings += sum(
            len(tuple(memory.crossed(lane.load, pc))) for lane, pc in zip(lanes, record["load_issues"], strict=True)
        )
    rebuilt, proof = verify_splices(donor, region, replacements, BASE, load_permitted=memory.permits)
    if canonical(rebuilt) != canonical(candidate):
        raise ValueError("packet report does not reconstruct the pinned witness")
    proof = {**proof, "crossed_disjoint_store_slots": crossings}
    if include_ownership:
        base = CertifiedBody(donor, dict.fromkeys(slot_positions(donor), "frozen"), ())
        return proof, _replace_slots(base, candidate, region.refs, generated, "packet", proof)
    return proof


@dataclass(frozen=True)
class CertifiedBody:
    tape: list
    ownership: dict
    proofs: tuple


def slot_positions(tape):
    for tick, bundle in enumerate(tape):
        for engine, slots in bundle.items():
            for index, _ in enumerate(slots):
                yield tick, engine, index


def _replace_slots(body, tape, replaced, generated, owner, proof):
    """Propagate ownership across the already-verified exterior slot mapping."""
    counts = Counter()
    ownership = {}
    replaced = set(replaced)
    superseded = Counter(body.ownership[ref] for ref in replaced)
    for old in slot_positions(body.tape):
        if old not in replaced:
            key = old[:2]
            ownership[(*key, counts[key])] = body.ownership[old]
            counts[key] += 1
    for key, count in generated.items():
        for index in range(counts[key], counts[key] + count):
            ownership[(*key, index)] = owner
    if ownership.keys() != set(slot_positions(tape)):
        raise ValueError("certified ownership does not cover the staged tape")
    stage = {
        "owner": owner,
        "parent_sha256": sha256(canonical(body.tape)),
        "program_sha256": sha256(canonical(tape)),
        "superseded_slots_by_owner": dict(superseded),
        **proof,
    }
    return CertifiedBody(tape, ownership, (*body.proofs, stage))


def apply_hash_plan(body, report):
    from scripts.research.frozen_hash_band import verify_recorded_plan

    tape, proof, replaced = verify_recorded_plan(body.tape, report, include_replaced_slots=True)
    generated = Counter((row["tick"], row["engine"]) for row in report["plan"])
    return _replace_slots(
        body,
        tape,
        replaced,
        generated,
        "hash",
        {**proof, "bands": report["bands"], "issued_by_engine": dict(Counter(row["engine"] for row in report["plan"]))},
    )


def apply_hash_certificate(body, report):
    if "stages" not in report:
        return apply_hash_plan(body, report)
    if report["source_sha256"] != sha256(canonical(body.tape)) or not report["stages"]:
        raise ValueError("hash tranche does not start from the certified body")
    for stage in report["stages"]:
        body = apply_hash_plan(body, stage)
    if report["program_sha256"] != sha256(canonical(body.tape)):
        raise ValueError("hash tranche does not end at the certified body")
    return body


def _frame_in_logical_scratch(packet):
    events, last, _, _ = frame.prove_envelope(packet)
    schedule = frame.construct(packet, events, last)
    writes, live = frame.scratch_liveness(schedule.donor)
    if any(0 in row for row in writes):
        raise ValueError("packet witness writes the native zero word")

    # The packet uses some of the reserved frame words. Preserve the native
    # zero and move the one conflicting early spill pointer through its use.
    early_home = frame.scratch_home(
        writes,
        live,
        3,
        14,
        1,
        set(range(1200, 1345)) | set(range(1437, 1536)),
    )
    for tick, _, bundle in frame.calendar(schedule):
        for engine, slots in bundle.items():
            for slot in slots:
                for field, adjust in scratch_fields(engine, slot):
                    if adjust:
                        raise ValueError("unsupported wrapper scratch offset")
                    if slot[field] == frame.SCRATCH_ZERO:
                        slot[field] = 0
                    if 3 <= tick <= 14 and slot[field] == 1324:
                        slot[field] = early_home

    # The virtual homes keep original memory snapshots distinct from packet
    # temporaries. The provenance verifier sees the shadow values at every
    # restore. No physical program is emitted at this intermediate width.
    physical_size = frame.machine.SCRATCH_SIZE
    resident_homes = range(physical_size, physical_size + 8 * len(frame.RESIDENT), 8)
    last_resident = resident_homes.stop
    logical_size = last_resident + len(frame.TAIL_HOME)
    schedule.donor = frame.rebind_loads(
        packet,
        frame.entry_loads(packet, events),
        resident_homes=resident_homes,
        scratch_size=logical_size,
    )
    residents = dict(zip(range(1440, 1536, 8), resident_homes, strict=True))
    tails = dict(zip(frame.TAIL_HOME, range(last_resident, logical_size), strict=True))
    for slot in schedule.inserted["alu"]:
        if slot[1] in tails:
            slot[1] = tails[slot[1]]
    for bundle in schedule.added[700:785]:
        for slot in bundle.get("store", ()):
            homes = residents if slot[0] == "vstore" else tails
            if slot[2] in homes:
                slot[2] = homes[slot[2]]

    frame.verify(packet, schedule, resident_homes=resident_homes, scratch_size=logical_size)
    return frame.materialize(schedule), logical_size, early_home


def _color(logical, logical_size):
    physical_size = frame.machine.SCRATCH_SIZE
    layout = ScratchLayout(logical, logical_size)
    assignment = allocate(layout, physical_size)
    tape = layout.lower(assignment)
    checked = verify_versions(logical, tape, logical_size, physical_size)
    changes = [0] * (2 * len(logical) + 1)
    for version in layout.offsets:
        changes[layout.born[version]] += 1
        changes[layout.last_read[version] + 1] -= 1
    if len(tape) != 888:
        raise ValueError("expected the original 888-bundle frame calendar")
    return tape, {
        "cycles": len(tape),
        "composed_slots": len(layout.slots),
        "verified_composed_scratch_reads": checked,
        "layout_components": len(layout.components),
        "recolored_components": sum(
            assignment[root] != component.origin for root, component in layout.components.items()
        ),
        "physical_scratch_words": physical_size,
        "scratch_high_water": max(assignment[root] + component.width for root, component in layout.components.items()),
        "peak_scratch_versions": max(accumulate(changes)),
        "program_sha256": sha256(canonical(tape)),
    }


def compose(packet):
    logical, logical_size, pointer_home = _frame_in_logical_scratch(packet)
    tape, result = _color(logical, logical_size)
    return tape, {
        **result,
        "packet_slots": {"load": 248, "alu": 248, "flow": 62},
        "early_logical_spill_pointer_home": pointer_home,
    }


def compose_certified(body, *, repair_seconds=10):
    """Verify the backup and memory frame around any certified 880-slot body."""
    events, last, _, _ = frame.prove_envelope(body.tape)
    scratch = frame.machine.SCRATCH_SIZE
    resident_homes = range(scratch, scratch + 8 * len(frame.RESIDENT), 8)
    tail_homes = tuple(range(resident_homes.stop, resident_homes.stop + len(frame.TAIL_HOME)))
    pointer_base = tail_homes[-1] + 1
    zero_word = pointer_base + 25
    logical_size = zero_word + 1
    homes = {
        "resident_homes": resident_homes,
        "scratch_size": logical_size,
    }

    def build_verified_frame():
        schedule = frame.construct(
            body.tape,
            events,
            last,
            tail_homes=tail_homes,
            pointer_base=pointer_base,
            zero_word=zero_word,
            **homes,
        )
        moves = retime_arithmetic(schedule, seconds=repair_seconds)
        frame.verify(body.tape, schedule, **homes)
        return schedule, moves

    try:
        schedule, moves = build_verified_frame()
    except (frame.BackupHomeConflict, frame.ScratchClobber):
        # Move early spill snapshots when their ordinary homes interfere.
        spilled_homes = range(logical_size, logical_size + 8 * len(frame.SPILLED[5:]), 8)
        logical_size = spilled_homes.stop
        homes.update(spilled_homes=spilled_homes, scratch_size=logical_size)
        schedule, moves = build_verified_frame()
    logical = frame.materialize(schedule)
    tape, result = _color(logical, logical_size)
    owners = {}
    for physical, (tick, native, wrapper) in enumerate(frame.calendar(schedule)):
        original = schedule.donor[tick] if native else {}
        for engine, slots in original.items():
            for slot, _ in enumerate(slots):
                owners[physical, engine, slot] = body.ownership[tick, engine, slot]
        for engine, slots in wrapper.items():
            start = len(original.get(engine, ()))
            for slot in range(start, start + len(slots)):
                owners[physical, engine, slot] = "frame"
    if owners.keys() != set(slot_positions(tape)):
        raise ValueError("composed ownership does not cover each physical issue")
    counts = {}
    for (_, engine, _), owner in owners.items():
        counts.setdefault(owner, Counter())[engine] += 1
    return tape, {
        **result,
        "compiler_proofs": body.proofs,
        "wrapper_issue_moves": moves,
        "owned_slots_by_engine": counts,
        "ownership_sha256": sha256(canonical([(*ref, owner) for ref, owner in sorted(owners.items())])),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("packet_witness", type=Path)
    parser.add_argument("packet_report", type=Path)
    parser.add_argument("--emit", type=Path)
    parser.add_argument("--seeds", type=int, default=64)
    parser.add_argument(
        "--hash-plan",
        action="append",
        type=Path,
        default=[],
        help="re-certify this hash-stage or multi-stage tranche; repeat in order",
    )
    parser.add_argument("--expect-body", type=Path, help="verify the final pre-frame witness digest")
    args = parser.parse_args()
    if args.seeds < 0:
        parser.error("--seeds must be nonnegative")
    donor = frame.load_donor(args.archive)
    metadata = json.loads(args.archive.read_bytes())
    packet = json.loads(args.packet_witness.read_bytes())["instrs"]
    previous = json.loads(args.packet_report.read_bytes())
    if args.hash_plan:
        packet_proof, body = audit_packet(donor, metadata, packet, previous, include_ownership=True)
        for path in args.hash_plan:
            body = apply_hash_certificate(body, json.loads(path.read_bytes()))
        if args.expect_body is not None:
            expected = json.loads(args.expect_body.read_bytes())["instrs"]
            if canonical(body.tape) != canonical(expected):
                raise ValueError("re-certified body differs from the supplied witness")
        tape, result = compose_certified(body)
    else:
        if args.expect_body is not None:
            parser.error("--expect-body requires at least one --hash-plan")
        packet_proof = audit_packet(donor, metadata, packet, previous)
        tape, result = compose(packet)
    samples = frame.replay(tape, (*frame.SEEDS, *range(args.seeds)))
    if set(samples) != {888}:
        raise ValueError("expected every composed replay to take 888 cycles")
    if args.emit is not None:
        artifact = {"forest_height": 10, "batch_size": 256, "rounds": 16, "values_only": True, "instrs": tape}
        write_new_or_equal(args.emit, json.dumps(artifact, separators=(",", ":")).encode())
    print(json.dumps({**result, "packet_proof": packet_proof, "validated_samples": len(samples)}, sort_keys=True))


if __name__ == "__main__":
    main()
