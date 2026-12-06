"""Stage five-word D5 records with weighted scratch affinities."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random

from overlay import Placement, semantic_load_ports, verify_scratch
from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from scripts.research.frozen_region import straight_line_slot_effects
from scripts.research.scratch_version_layout import Component, ScratchLayout, _first_fit, _place, _repack_one, allocate
from study import XOR_MASK, entry
from upstream.tests import frozen_problem as isa

PIN = "9e9a9cf624a2b853faaef3a02c798a3e96b5a91aa52d8514600cb9859a4aaa55"
DEADLINE = 75
PACK_BASE = 24
# The sixteen pair anchors aligned with the retained raw Tree VLOAD / restore
# blocks otherwise tie new record lanes to their existing full-kernel registers.
BOUNDARY_REMATERIALIZATIONS = tuple(divmod(5 * row + 3, 8) for row in range(0, 32, 2))


def require(ok, message):
    if not ok:
        raise ValueError(message)


class Affinities:
    """Offsets are measured relative to a reaching scratch version's component."""

    def __init__(self):
        self.parent = {}
        self.delta = {}

    def find(self, v):
        parent = self.parent.setdefault(v, v)
        if parent == v:
            return v, 0
        root, offset = self.find(parent)
        self.parent[v] = root
        self.delta[v] += offset
        return root, self.delta[v]

    def after(self, first, word, lanes):
        a, x = self.find(first)
        b, y = self.find(word)
        if a == b:
            require(y - x == lanes, "inconsistent lane binding")
        else:
            self.parent[b] = a
            self.delta[b] = lanes + x - y


def preserve_placement(components, stable, pinned):
    occupied = [0] * isa.SCRATCH_SIZE
    assignment = {}
    pending = []
    owners = defaultdict(list)
    for root, base in pinned.items():
        component = components[root]
        require(
            0 <= base <= len(occupied) - component.width
            and not any(occupied[base + off] & span for off, span in component.spans.items()),
            f"old live-out register location conflicts {root=} {base=} width={component.width} blockers="
            + str(
                [(r, x) for off, span in component.spans.items() for r, x, other in owners[base + off] if other & span]
            ),
        )
        _place(occupied, component, base)
        for off, span in component.spans.items():
            owners[base + off].append((root, off, span))
        assignment[root] = base
    for root, component in components.items():
        if root in pinned:
            continue
        base = stable.get(root, -1)
        if 0 <= base <= len(occupied) - component.width and not any(
            occupied[base + off] & span for off, span in component.spans.items()
        ):
            assignment[root] = base
            _place(occupied, component, base)
        else:
            pending.append((root, component))
    for root, component in sorted(
        pending, key=lambda x: (-x[1].width, -sum(s.bit_count() for s in x[1].spans.values()))
    ):
        base = _first_fit(component, occupied)
        if base is not None:
            _place(occupied, component, base)
        else:
            base = None if pinned else _repack_one(component, components, assignment, occupied)
        if base is None:
            raise ValueError(f"cannot rebind pending width {component.width} component")
        assignment[root] = base
    return assignment


def place_affinities(plan, pinned_words=None):
    pinned_words = pinned_words or {}
    layout = plan.layout
    layout.slots = list(plan.claimed_slots())
    layout.tape = [{} for _ in range(plan.end)]
    for t, e, *_ in layout.slots:
        layout.tape[t].setdefault(e, [])
    affinity = Affinities()
    last = {}
    for row in layout.slots:
        tick, engine, operation, _ = row
        writes, _ = straight_line_slot_effects(engine, operation)
        for group in plan.members[id(row)]:
            for lane, version in enumerate(group):
                affinity.after(group[0], version, lane)
        for group in plan.members[id(row)][len(writes) :]:
            for version in group:
                last[version] = max(last.get(version, 0), 2 * tick)
    for version in pinned_words:
        affinity.find(version)
        last[version] = 2 * plan.end
    by_group = defaultdict(list)
    for version in affinity.parent:
        root, off = affinity.find(version)
        by_group[root].append((version, off))
    components, offsets, stable, pinned = {}, {}, {}, {}
    peak_changes = [0] * (2 * plan.end + 2)
    for root, versions in by_group.items():
        lo = min(x for _, x in versions)
        spans = defaultdict(int)
        for version, off in versions:
            off -= lo
            if version in pinned_words:
                base = pinned_words[version] - off
                if root in pinned:
                    require(pinned[root] == base, f"new staging ties incompatible native live-outs {root} {version}")
                pinned[root] = base
            begin = layout.born[version]
            end = max(begin, last.get(version, 0)) + 1
            mask = (1 << end) - (1 << begin)
            require(not spans[off] & mask, "simultaneously live words forced onto one lane")
            spans[off] |= mask
            offsets[version] = off
            peak_changes[begin] += 1
            peak_changes[end] -= 1
        # Prefer the original location where new weighted affinities permit it.
        origins = Counter(
            layout.words[v] - off + lo for v, off in versions if 0 <= layout.words[v] - off + lo < isa.SCRATCH_SIZE
        )
        origin = origins.most_common(1)[0][0] if origins else 0
        components[root] = Component(origin, max(spans) + 1, dict(spans))
        if len(origins) == 1 and sum(origins.values()) == len(versions):
            stable[root] = origin
    for version in affinity.parent:
        layout.parents[version] = affinity.find(version)[0]
    layout.components, layout.offsets = components, offsets
    live = peak = 0
    for change in peak_changes:
        live += change
        peak = max(peak, live)
    try:
        try:
            assignment = preserve_placement(layout.components, stable, pinned)
        except ValueError:
            if pinned:
                raise
            assignment = allocate(layout, isa.SCRATCH_SIZE, repack_one=True)
        physical = layout.lower(assignment)
    except ValueError as error:
        raise ValueError(f"{error}, peak {peak}") from error
    verify_scratch(plan, physical)
    return physical, peak


def inspect(tape, plan):
    snapshots, old_stores, original_payloads = {}, {}, {}
    lookup = {(t, e, tuple(op)): i for i, (t, e, op, _) in enumerate(plan.old)}
    for header in (7, 8):
        words, indices, values = entry(header)
        memory = list(map(constant, words)) + [Word(origin=i) for i in range(header, values + 256)]
        scratch = [constant(0)] * isa.SCRATCH_SIZE
        facts = {}
        staged = {}
        for tick, bundle in enumerate(tape[:DEADLINE]):
            for op in bundle.get("store", ()):
                if op[0] == "vstore" and indices + 24 <= scratch[op[1]].const < indices + 120:
                    idx = lookup[tick, "store", tuple(op)]
                    displacement = scratch[op[1]].const - indices - 24
                    data = plan.original_members[idx][1]
                    staged[displacement] = idx
                    for lane in range(8):
                        atom = scratch[op[2] + lane]
                        row, role = divmod(displacement + lane, 3)
                        require(
                            atom == Word(origin=header + (63 + 2 * row, 64 + 2 * row, 31 + row)[role], mask=XOR_MASK),
                            "unexpected original D5 payload",
                        )
                        if header == 7:
                            original_payloads[row, role] = data[lane]
                        else:
                            require(original_payloads[row, role] == data[lane], "ABI-specific payload source")
            event = bundle_effect(bundle, scratch, memory, tick=tick)
            for engine, slots in bundle.items():
                for op in slots:
                    idx = lookup[tick, engine, tuple(op)]
                    writes, _ = straight_line_slot_effects(engine, op)
                    if writes:
                        ((base, width),) = writes
                        for lane in range(width):
                            result = event.scratch_writes[base + lane]
                            if result.const is not None:
                                facts[plan.original_members[idx][0][lane]] = result.const
            commit(event, scratch, memory)
        snapshots[header] = facts
        if header == 7:
            old_stores = staged
        else:
            require(staged == old_stores, "ABI-specific stage owners")
    require(len(original_payloads) == 96 and len(old_stores) == 12, "ordinary D5 layout changed")
    relative, immediate = {}, {}
    for version, value in sorted(snapshots[7].items(), key=lambda x: (plan.ready(x[0]), x[0])):
        other = snapshots[8].get(version)
        if other == value + 1:
            relative.setdefault(value - 7, version)
        if other == value:
            immediate.setdefault(value, version)
    return original_payloads, old_stores, relative, immediate


def setup(tape, *, copies, early=False, fields=(0, 1, 2, 3, 4)):
    layout = ScratchLayout(tape, isa.SCRATCH_SIZE)
    plan = Placement(tape, layout, list(range(len(tape))), len(tape))
    orig, old_stores, relative, immed = inspect(tape, plan)
    replaced = set(old_stores.values())
    for idx, (tick, engine, slot, operands) in enumerate(plan.old):
        if idx not in replaced:
            plan.issue(tick, engine, slot, operands, old_id=idx)

    def addition(a, b):
        t = plan.reserve("alu", max(plan.ready(a), plan.ready(b)), DEADLINE - 2)
        new = plan.value(t, 1)
        plan.issue(t, "alu", ("+", 0, 0, 0), [(1, new, 0), (2, a, 0), (3, b, 0)], reads=[(a, 1), (b, 1)])
        return new

    def paid_relative(offset):
        candidates = [
            (version, immed[(offset - old) % 2**32])
            for old, version in relative.items()
            if (offset - old) % 2**32 in immed
        ]
        a, b = min(candidates, key=lambda pair: max(map(plan.ready, pair)))
        return addition(a, b)

    anchors = {}
    for i, off in enumerate(range(119, 503, 6)):
        if off in relative:
            anchors[i] = relative[off]
        else:
            shift = 6 * (i % 4)
            anchors[i] = paid_relative(off) if early else addition(relative[off - shift], immed[shift])

    block_addresses = {}
    for block in range(20):
        offset = 2047 + 24 + 8 * block
        if offset in relative:
            block_addresses[block] = relative[offset]
        else:
            block_addresses[block] = paid_relative(offset) if early else addition(relative[offset - 64], immed[64])

    payload = []
    for row in range(32):
        original = [orig[row, role] for role in range(3)]
        values = [*original, anchors[2 * row], anchors[2 * row + 1]]
        payload.extend(values[role] for role in fields)
    copies_added = 0
    block_jobs = []
    for block, addr in block_addresses.items():
        members = payload[8 * block : 8 * (block + 1)]
        if copies:
            for i in range(8):
                if (block, i) in copies:
                    row, lane = divmod(8 * block + i, 5)
                    role = fields[lane]
                    if early and role >= 3:
                        members[i] = paid_relative(119 + 12 * row + 6 * (role - 3))
                    else:
                        members[i] = addition(members[i], 0)
                    copies_added += 1
        earliest = max(map(plan.ready, [addr, *members]))
        block_jobs.append((earliest, block, addr, members))
    placed = {}
    for earliest, block, addr, members in sorted(block_jobs):
        t = plan.reserve("store", earliest, DEADLINE - 1)
        plan.issue(
            t,
            "store",
            ("vstore", 0, 0),
            [(1, addr, 0), (2, members[0], 0)],
            members=[(addr,), tuple(members)],
            reads=[(addr, 1), *((v, 1) for v in members)],
        )
        placed[block] = t
    return plan, placed, copies_added


def check_live_prefix_reads(original, result, original_plan, source_slots, source_members):
    # The producer cut is taken at the same native clock. Check all original
    # address ports and demand of loads that can observe the rearranged table.
    semantic = semantic_load_ports(source_slots, source_members)
    order = defaultdict(Counter)
    mapped = defaultdict(list)
    for idx, (tick, engine, _, _) in original_plan.kept.items():
        old = original_plan.old[idx][2]
        new = result[tick][engine][order[tick][engine]]
        order[tick][engine] += 1
        if engine == "load" and old[0] != "const":
            mapped[tick].append((idx, old, new))
    checked = 0
    for header in (7, 8):
        words, indices, values = entry(header)
        original_memory = list(map(constant, words)) + [Word(origin=i) for i in range(header, values + 256)]
        replacement_memory = original_memory.copy()
        before, after = [constant(0)] * isa.SCRATCH_SIZE, [constant(0)] * isa.SCRATCH_SIZE
        for tick in range(DEADLINE):
            for idx, old, new in mapped[tick]:
                offset = old[3] if old[0] == "load_offset" else 0
                addresses = before[old[2] + offset].values
                require(
                    addresses is not None and after[new[2] + offset].values == addresses,
                    f"prefix load addr mismatch: {header=} {tick=} {old=}",
                )
                for addr in addresses:
                    for lane in semantic[idx]:
                        pos = addr + lane
                        if indices + PACK_BASE <= pos < indices + PACK_BASE + 160:
                            checked += 1
                            original_word = original_memory[pos]
                            require(
                                original_word == replacement_memory[pos]
                                and (original_word.origin is not None or original_word.const is not None),
                                f"new table overwrote an independently live read: {header=} {tick=} {pos=}",
                            )
            commit(bundle_effect(original[tick], before, original_memory, tick=tick), before, original_memory)
            commit(bundle_effect(result[tick], after, replacement_memory, tick=tick), after, replacement_memory)
    return checked


def frame_demo(original, physical, pinned_words=(), fields=(0, 1, 2, 3, 4)):
    for header in (7, 8):
        words, indices, values = entry(header)
        base = indices + 24
        whole = range(base, base + 160)
        entry_words = list(map(constant, words)) + [Word(origin=i) for i in range(header, values + 256)]
        expected = []
        for row in range(32):
            row_words = [
                *(Word(origin=header + x, mask=XOR_MASK) for x in (63 + 2 * row, 64 + 2 * row, 31 + row)),
                constant(header + 119 + 12 * row),
                constant(header + 125 + 12 * row),
            ]
            expected.extend(row_words[role] for role in fields)

        def symbolic(tape):
            memory = entry_words[:]
            scratch = [constant(0)] * isa.SCRATCH_SIZE
            for tick, bundle in enumerate(tape):
                commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
            return memory

        before = symbolic(original)
        after = symbolic(physical)
        require(after[base : base + 160] == expected, "incorrect five-word payload")
        require(
            before[:base] == after[:base] and before[base + 160 :] == after[base + 160 :],
            "changed another symbolic memory cell in the startup cut",
        )

        for seed in (123, 9241):
            rng = random.Random(seed)
            memory = [*words, *(rng.getrandbits(32) for _ in entry_words[header:])]
            simulator = isa.Machine(memory, physical, isa.DebugInfo({}), n_cores=1)
            simulator.enable_pause = simulator.enable_debug = False
            simulator.run()
            expect = [memory[w.origin] ^ w.mask if w.origin is not None else w.const for w in expected]
            require([simulator.mem[a] for a in whole] == expect, "incorrect physical D5 payload")
            baseline = isa.Machine(memory, original, isa.DebugInfo({}), n_cores=1)
            baseline.enable_pause = baseline.enable_debug = False
            baseline.run()
            require(
                baseline.mem[:base] == simulator.mem[:base]
                and baseline.mem[base + 160 :] == simulator.mem[base + 160 :],
                "changed another physical memory cell in the setup cut",
            )
            require(
                all(baseline.cores[0].scratch[x] == simulator.cores[0].scratch[x] for x in pinned_words),
                "setup cut changed the original native scratch live-out",
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("affine_overlay", type=Path)
    parser.add_argument("--emit", type=Path)
    args = parser.parse_args()
    tape = json.loads(args.affine_overlay.read_text())
    require(sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest() == PIN, "bad full overlay identity")
    prefix = tape[:DEADLINE]
    full, _, _ = setup(tape, copies=())
    try:
        _, full_peak = place_affinities(full)
        full_scope = {"allocated": True, "peak_live_scratch": full_peak}
    except ValueError as error:
        full_scope = {"allocated": False, "placement_message": str(error)}
    original_layout = ScratchLayout(tape, isa.SCRATCH_SIZE)
    pins = {
        v: original_layout.words[v]
        for v in original_layout.offsets
        if original_layout.born[v] < 2 * DEADLINE <= original_layout.last_read[v]
    }
    controls = {}
    for kind, remat, keep in (
        ("independent_prefix", (), {}),
        ("prefix_pinned_to_native_liveouts", BOUNDARY_REMATERIALIZATIONS, pins),
    ):
        plan, placed, copies = setup(prefix, copies=remat, early=bool(keep))
        built, peak = place_affinities(plan, keep)
        changed_reads = check_live_prefix_reads(prefix, built, plan, full.old, full.original_members)
        frame_demo(prefix, built, keep.values())
        if args.emit and keep:
            args.emit.write_text(json.dumps(built, separators=(",", ":")) + "\n")
        counts = Counter(e for b in built for e, slots in b.items() for _ in slots)
        controls[kind] = {
            "cycles": len(built),
            "issue_counts": counts,
            "added_anchor_rematerializations": copies,
            "checked_live_prefix_reads_in_new_records": changed_reads,
            "pinned_liveout_words": len(keep),
            "peak_live_scratch_words": peak,
            "wide_stage_ticks": placed,
            "ordered_prefix_sha256": sha256(json.dumps(built, separators=(",", ":")).encode()).hexdigest(),
        }
    print(
        json.dumps(
            {
                "baseline_prefix_counts": Counter(e for b in prefix for e, slots in b.items() for _ in slots),
                "controls": controls,
                "full_unchanged_consumer_scratch_scope": full_scope,
                "input_tape_sha256": PIN,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
