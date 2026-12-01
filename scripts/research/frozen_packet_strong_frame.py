"""Compose the fixed 62-stream packet witness and the frozen7 frame."""

import argparse
from itertools import accumulate
import json
from pathlib import Path
from scripts.public_kernel_archive import canonical, sha256, write_new_or_equal
from scripts.research.demanded_packet_select import SelectView, verify_splices
from scripts.research import public_880_frame as frame
from scripts.research.frozen_packet_envelope import _collect
from scripts.research.frozen_region import FrozenRegion
from scripts.research.packet_load_windows import Footprints
from scripts.research.reduced_exact import BASE
from scripts.research.scratch_version_layout import ScratchLayout, allocate, scratch_fields, verify_versions
from verification.memory_alias import MemLayout

PACKET_SHA = "3acccf5b57d59d56fbf359387a99ebcbe7a5c3b86b536b283445b89b20762273"
DONOR_SHA = "40df13783044d0d9f41c58cf749978663383cef8e956a02171d736581c64cfb4"


def audit_packet(donor, metadata, candidate, report):
    if sha256(canonical(donor)) != DONOR_SHA or report["capture_sha256"] != DONOR_SHA:
        raise ValueError("expected the pinned 880 archive")
    mode = report["modes"]["no_hint"]
    if (mode["donor_timing_hints"] or mode["timing_hint_count"]
            or mode["witness_sha256"] != PACKET_SHA
            or sha256(canonical(candidate)) != PACKET_SHA):
        raise ValueError("expected the no-hint 62-stream packet witness")
    index = FrozenRegion(donor, (), start=0, stop=len(donor))
    sites, _, _ = _collect(donor, index, None, 8)
    selected = {tuple(record["group_parity"]): record for record in mode["selected"]}
    if len(selected) != 62 or sites.keys() != selected.keys():
        raise ValueError("expected the complete 62-stream packet witness")
    memory = Footprints(
        donor, MemLayout.from_metadata(metadata, require_complete=True),
        zero_indices=frame.INITIAL_INDEX_READS,
    )
    refs = [ref for site in sites.values() for ref in site.region.refs]
    region = index.with_selection(
        refs, start=min(site.region.window.start for site in sites.values()),
        stop=max(site.region.window.stop for site in sites.values()),
    )
    replacements = []
    crossings = 0
    for key, site in sites.items():
        record = selected[key]
        lanes = site.lanes
        form = dict(record["placement"])
        view = form["view"]
        form["view"] = SelectView(view["dest"], view["predicate"], tuple(view["offsets"]))
        bases = form["packet_bases"]
        code = [(pc, "load", ("vload", base, lane.pointer.word))
                for pc, base, lane in zip(record["load_issues"], bases, lanes, strict=True)]
        code += [(pc, "alu", ("^", lane.root.word, lane.state.word, base + 2))
                 for pc, base, lane in zip(record["root_issues"], bases, lanes, strict=True)]
        code.append((record["select_issue"], "flow",
                     ("vselect", view["dest"], view["predicate"], *form["select_sources"])))
        replacements.append((lanes, form, code))
        crossings += sum(
            len(tuple(memory.crossed(lane.load, pc)))
            for lane, pc in zip(lanes, record["load_issues"], strict=True)
        )
    rebuilt, proof = verify_splices(donor, region, replacements, BASE, load_permitted=memory.permits)
    if canonical(rebuilt) != canonical(candidate):
        raise ValueError("packet report does not reconstruct the pinned witness")
    return {**proof, "crossed_disjoint_store_slots": crossings}


def _frame_in_logical_scratch(packet):
    events, last, _, _ = frame.prove_envelope(packet)
    schedule = frame.construct(packet, events, last)
    writes, live = frame.scratch_liveness(schedule.donor)
    if any(0 in row for row in writes):
        raise ValueError("packet witness writes the native zero word")

    # The packet uses some of the reserved frame words. Preserve the native
    # zero and move the one conflicting early spill pointer through its use.
    early_home = frame.scratch_home(
        writes, live, 3, 14, 1, set(range(1200, 1345)) | set(range(1437, 1536)),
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
        packet, frame.entry_loads(packet, events),
        resident_homes=resident_homes, scratch_size=logical_size,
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


def compose(packet):
    logical, logical_size, pointer_home = _frame_in_logical_scratch(packet)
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
        "packet_slots": {"load": 248, "alu": 248, "flow": 62},
        "composed_slots": len(layout.slots),
        "verified_composed_scratch_reads": checked,
        "layout_components": len(layout.components),
        "recolored_components": sum(
            assignment[root] != component.origin for root, component in layout.components.items()
        ),
        "early_logical_spill_pointer_home": pointer_home,
        "physical_scratch_words": physical_size,
        "scratch_high_water": max(
            assignment[root] + component.width for root, component in layout.components.items()
        ),
        "peak_scratch_versions": max(accumulate(changes)),
        "program_sha256": sha256(canonical(tape)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("packet_witness", type=Path)
    parser.add_argument("packet_report", type=Path)
    parser.add_argument("--emit", type=Path)
    parser.add_argument("--seeds", type=int, default=64)
    args = parser.parse_args()
    if args.seeds < 0:
        parser.error("--seeds must be nonnegative")
    donor = frame.load_donor(args.archive)
    metadata = json.loads(args.archive.read_bytes())
    packet = json.loads(args.packet_witness.read_bytes())["instrs"]
    previous = json.loads(args.packet_report.read_bytes())
    packet_proof = audit_packet(donor, metadata, packet, previous)
    tape, result = compose(packet)
    samples = frame.replay(tape, (*frame.SEEDS, *range(args.seeds)))
    if set(samples) != {888}:
        raise ValueError("expected every composed replay to take 888 cycles")
    if args.emit is not None:
        artifact = {"forest_height": 10, "batch_size": 256, "rounds": 16,
                    "values_only": True, "instrs": tape}
        write_new_or_equal(args.emit, json.dumps(artifact, separators=(",", ":")).encode())
    print(json.dumps({**result, "packet_proof": packet_proof, "validated_samples": len(samples)},
                     sort_keys=True))


if __name__ == "__main__":
    main()
