"""Keep existing raw D7 VLOAD versions for an ABI-safe zero-copy restore."""

from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
import json
import random

from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from scripts.research.scratch_version_layout import ScratchLayout, _first_fit, _place, allocate, verify_versions
from upstream.tests import frozen_problem as isa


def scratch_sources(tape, layout, entry_words, tree, size, *, start=127):
    """Find the exact producer and address versions of the original 48 loads."""
    scratch = [constant(0)] * isa.SCRATCH_SIZE
    memory = list(map(constant, entry_words)) + [Word(origin=i) for i in range(tree, size)]
    sources = {}
    for tick, engine, slot, operands in layout.slots:
        if engine == "load" and slot[0] == "vload":
            sources[tick, slot[1]] = operands
    blocks = {}
    for tick, bundle in enumerate(tape):
        for slot in bundle.get("load", ()):
            if slot[0] != "vload":
                continue
            base = scratch[slot[2]].const
            if base not in range(tree + start, tree + 511, 8):
                continue
            if base - tree in blocks:
                continue
            if memory[base : base + 8] != [Word(origin=i) for i in range(base, base + 8)]:
                raise ValueError("raw source is already overwritten")
            data, pointer = sources[tick, slot[1]]
            blocks[base - tree] = (data[1], pointer[1])
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    if len(blocks) != (511 - start) // 8:
        raise ValueError("missing directly loaded eight-word raw block")
    return blocks


def rebuild_components(layout):
    spans = defaultdict(dict)
    counts = [0] * (2 * len(layout.tape) + 2)
    for version, offset in layout.offsets.items():
        start = layout.born[version]
        end = layout.last_read[version] + 1
        mask = (1 << end) - (1 << start)
        group = spans[layout.root(version)]
        prior = group.get(offset, 0)
        if prior & mask:
            raise ValueError("extended versions tie incompatible scratch offsets")
        group[offset] = prior | mask
        counts[start] += 1
        counts[end] -= 1
    layout.components = {root: replace(original, spans=spans[root]) for root, original in layout.components.items()}
    live = peak = 0
    for change in counts:
        live += change
        peak = max(peak, live)
    return peak


def run(tape, get_entry, cycles=860, *, keep=48):
    words7, _, values7 = get_entry(7)
    words8, _, values8 = get_entry(8)
    layout = ScratchLayout(tape, isa.SCRATCH_SIZE)
    blocks = scratch_sources(tape, layout, words7, 7, values7 + 256)
    if blocks != scratch_sources(tape, layout, words8, 8, values8 + 256):
        raise ValueError("the two ABIs do not share original restore slots")

    vacant = (tick for tick in range(770, cycles) for _ in range(2 - len(tape[tick].get("store", ()))))
    # The final eight-word block includes the late live original read at 784.
    order = [503, *sorted(base for base in blocks if base != 503)][:keep]
    scheduled = defaultdict(list)
    for base in order:
        tick = next(vacant)
        data, pointer = blocks[base]
        if base == 503 and tick >= 784:
            raise ValueError("did not restore before the original tree reader")
        for version in [*range(data, data + 8), pointer]:
            layout.last_read[version] = max(layout.last_read[version], 2 * tick)
        slot = (tick, "store", ("vstore", 0, 0), [(1, pointer, 0), (2, data, 0)])
        layout.slots.append(slot)
        scheduled[tick].append(base)

    peak = rebuild_components(layout)
    try:
        bases = allocate(layout, isa.SCRATCH_SIZE, repack_one=True)
        policy = "existing"
    except ValueError:
        policies = (
            ("width then volume", lambda c: (-c.width, -sum(s.bit_count() for s in c.spans.values()))),
            (
                "largest live component first",
                lambda c: (
                    -(
                        max(s.bit_length() for s in c.spans.values())
                        - min((s & -s).bit_length() for s in c.spans.values())
                    )
                    * c.width,
                ),
            ),
            ("first live then width", lambda c: (min((s & -s).bit_length() for s in c.spans.values()), -c.width)),
        )
        for policy, priority in policies:
            occupied, bases = [0] * isa.SCRATCH_SIZE, {}
            for root, component in sorted(layout.components.items(), key=lambda item: priority(item[1])):
                base = _first_fit(component, occupied)
                if base is None:
                    break
                _place(occupied, component, base)
                bases[root] = base
            else:
                break
        else:
            raise ValueError(f"could not allocate {peak} live words")
    layout.tape = [
        bundle | {"store": bundle.get("store", [])} if tick in scheduled else bundle for tick, bundle in enumerate(tape)
    ]

    physical = layout.lower(bases)
    original_ops = [
        {engine: new[engine][: len(slots)] for engine, slots in old.items()}
        for old, new in zip(tape, physical, strict=True)
    ]
    checked = verify_versions(tape, original_ops, isa.SCRATCH_SIZE, isa.SCRATCH_SIZE)
    for header in (7, 8):
        words, _, values = get_entry(header)
        memory = list(map(constant, words)) + [Word(origin=i) for i in range(header, values + 256)]
        original = memory[:]
        scratch = [constant(0)] * isa.SCRATCH_SIZE
        for tick, bundle in enumerate(physical):
            original_store_count = len(tape[tick].get("store", ()))
            extra = bundle.get("store", ())[original_store_count:]
            for base, (_, address, data) in zip(scheduled.get(tick, ()), extra, strict=True):
                actual = scratch[address].const
                if actual != header + base or scratch[data : data + 8] != original[actual : actual + 8]:
                    raise ValueError("recolored restore lacks a live original payload or address")
            commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
        if memory[: header + 2047] != original[: header + 2047]:
            raise ValueError("unexpected protected-memory difference after restoration")
        for seed in (123, 9241):
            rng = random.Random(seed)
            tree = isa.Tree(10, [rng.getrandbits(32) for _ in range(2047)])
            inputs = isa.Input([0] * 256, [rng.getrandbits(32) for _ in range(256)], 16)
            image = [*words, *tree.values, *inputs.indices, *inputs.values]
            machine = isa.Machine(image, physical, isa.DebugInfo({}), n_cores=1)
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            isa.reference_kernel(tree, inputs)
            if (
                machine.mem[values : values + 256] != inputs.values
                or machine.mem[: header + 2047] != image[: header + 2047]
            ):
                raise ValueError(f"full-range replay failed for header {header} and seed {seed}")

    return {
        "full_native_cycles": len(physical),
        "ordered_native_control_sha256": sha256(json.dumps(physical, separators=(",", ":")).encode()).hexdigest(),
        "reaching_native_words_checked": checked,
        "original_raw_load_versions_retained": len(order),
        "unretained_raw_blocks": sorted(blocks.keys() - set(order)),
        "added_LOAD": 0,
        "added_arithmetic": 0,
        "added_FLOW": 0,
        "added_STORE": len(order),
        "peak_live_scratch_words": peak,
        "allocation_priority": policy,
        "first_restore_tick": min(scheduled),
        "last_restore_tick": max(scheduled),
    }
