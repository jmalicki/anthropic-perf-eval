"""Price a reversible full-width D7 permutation and audit the native lease clocks."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random

from compare import PINNED, program
import overlay
import retain
from scripts.research.frame_provenance import N, V, Word, bundle_effect, commit, constant, runs
from scripts.research.public_861_endpoint_bound import scratch_access
from upstream.tests import frozen_problem as isa

COUNT = 256
TREE_WORDS = 2047
ROWS = 128
PACKED_WORDS = 3 * ROWS
FIRST_NODE = 127
XOR_MASK = 0xB55A4F09
PERMUTATION = tuple(
    3 * index + 2 if index < ROWS else 3 * ((index - ROWS) // 2) + index % 2 for index in range(PACKED_WORDS)
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def entry(header):
    indices = header + TREE_WORDS
    values = indices + COUNT
    words = [16, TREE_WORDS, COUNT, 10, header, indices, values]
    if header == 8:
        words.append(values + COUNT)
    return words, indices, values


def expected_words(entry_tree, mask):
    result = [None] * PACKED_WORDS
    for index, position in enumerate(PERMUTATION):
        result[position] = entry_tree[FIRST_NODE + index] ^ mask
    return result


def live_out(tape):
    live = set()
    after = [None] * len(tape)
    for tick in reversed(range(len(tape))):
        after[tick] = frozenset(live)
        for engine, slots in tape[tick].items():
            for slot in slots:
                _, written = scratch_access(engine, tuple(slot))
                live.difference_update(written)
        for engine, slots in tape[tick].items():
            for slot in slots:
                reads, _ = scratch_access(engine, tuple(slot))
                live.update(reads)
    return after


def native_events(tape, header, after):
    header_words, indices, values = entry(header)
    memory = [constant(word) for word in header_words] + [Word(origin=i) for i in range(header, values + COUNT)]
    scratch = [constant(0)] * N
    tree_reads, input_reads = defaultdict(set), defaultdict(set)
    final_stores = {}
    staged, gathers = [], []
    D7_ports = Counter()
    scratch_writes = []
    all_payload_reads = defaultdict(set)
    packed = indices + 120
    starts = frozenset(range(packed, packed + PACKED_WORDS, 3))
    predecessors = [None] * PACKED_WORDS
    for tick, bundle in enumerate(tape):
        event = bundle_effect(bundle, scratch, memory, tick=tick)
        scratch_writes.append(frozenset(event.scratch_writes))
        for slot in bundle.get("load", ()):
            op, dest, pointer, *args = slot
            if op == "const":
                continue
            offset = args[0] if op == "load_offset" else 0
            bases = scratch[pointer + offset].values
            width = V if op == "vload" else 1
            used = tuple(lane for lane in range(width) if dest + offset + lane in after[tick])
            if bases == starts:
                require(
                    op == "vload" and set((0, 1, 2)).issubset(used),
                    f"unexpected D7 gather geometry: {tick=} {op=} {used=}",
                )
                gathers.append(tick)
                D7_ports[",".join(map(str, used))] += 1
            for base in bases:
                for lane in used:
                    address = base + lane
                    all_payload_reads[address].add(tick)
                    if header <= address < indices:
                        tree_reads[address - header].add(tick)
                    if values <= address < values + COUNT and memory[address].origin == address:
                        input_reads[address - values].add(tick)
        for op, pointer, payload in bundle.get("store", ()):
            base = scratch[pointer].const
            require(base is not None, "expected static store address")
            if values <= base < values + COUNT:
                for address in range(base, base + (V if op == "vstore" else 1)):
                    final_stores[address - values] = tick
            if op != "vstore" or not packed <= base < packed + PACKED_WORDS:
                continue
            data = scratch[payload : payload + V]
            if all(
                word.origin is not None and header + FIRST_NODE <= word.origin < header + FIRST_NODE + PACKED_WORDS
                for word in data
            ):
                staged.append((tick, base - packed, payload))
                for lane, word in enumerate(data):
                    require(word.mask == XOR_MASK, "unexpected D7 encoding")
                    predecessors[base - packed + lane] = word.origin - header
        commit(event, scratch, memory)
    require(predecessors == expected_words(range(TREE_WORDS), 0), "native permutation disagrees")
    require(len(staged) == 48 and len(gathers) == 256, "unexpected D7 issue counts")
    require(set(input_reads) == set(final_stores) == set(range(COUNT)), "unexpected Values frame")
    return staged, gathers, scratch_writes, tree_reads, input_reads, final_stores, all_payload_reads, D7_ports


def placement(base, staged, gathers, scratch_writes, tree_reads):
    # A relocated store may be delayed, but this screen fixes the real physical
    # versions supplying its eight words. It grants its address and STORE port.
    first, last = min(gathers), max(gathers)
    overwritten = set(range(base, base + PACKED_WORDS))
    readers_inside = {word for word in overwritten if any(first <= tick <= last for tick in tree_reads[word])}
    restore_deadline = min(
        (tick for word in overwritten for tick in tree_reads[word] if tick > last),
        default=None,
    )
    failures = []
    delayed = 0
    for tick, offset, payload in staged:
        required = max(
            (t for a in range(base + offset, base + offset + V) for t in tree_reads[a] if t < first),
            default=-1,
        )
        if required <= tick:
            continue
        delayed += 1
        source_interval = set(range(payload, payload + V))
        available = next(
            (t for t in range(tick, first) if scratch_writes[t] & source_interval),
            first - 1,
        )
        if required > available:
            failures.append(
                {
                    "old_store_tick": tick,
                    "destination": [base + offset, base + offset + V],
                    "last_original_reader": required,
                    "last_original_payload_tick": available,
                }
            )
    return {
        "base": base,
        "live_originals_read_during_D7_epoch": len(readers_inside),
        "old_8word_sources_that_fail": failures,
        "startup_STOREs_to_delay": delayed,
        "first_later_original_reader": restore_deadline,
        "independent_displaced_words_outside_D7_sources": len(
            overwritten - set(range(FIRST_NODE, FIRST_NODE + PACKED_WORDS))
        ),
    }


def ledger(tape, header, after):
    staged, gathers, writes, reads, entry_reads, final, payload_reads, ports = native_events(tape, header, after)
    _, indices, values = entry(header)
    first, last = min(gathers), max(gathers)
    options = [placement(base, staged, gathers, writes, reads) for base in range(TREE_WORDS - PACKED_WORDS + 1)]
    compatible = [p for p in options if not p["live_originals_read_during_D7_epoch"]]
    best = min(compatible, key=lambda p: (len(p["old_8word_sources_that_fail"]), p["base"]))
    d7_payload = set(range(indices + 120, indices + 120 + PACKED_WORDS))
    latest_capture = sorted(tick + 1 for tick, _, _ in staged)
    captured = 0
    capture_clocks = Counter()
    for tick in range(860):
        # Scheduling a ready capture never displaces a more urgent job:
        # all equal-width captures share a deadline in this relaxation.
        for _ in range(2 - len(tape[tick].get("load", ()))):
            if captured < len(latest_capture) and latest_capture[captured] <= tick:
                captured += 1
                capture_clocks[tick] += 1
    phase = []
    for tick in (43, 70, 90, 103, 104, 120, 250, 566, 768, 769, 770, 784, 859):
        released = {values + word for word in entry_reads if max(entry_reads[word]) <= tick < final[word]}
        apparently_free = {a for a in released if not any(tick < t for t in payload_reads[a])}
        # Future staging writes also block arbitrary new long-lived contents.
        phase.append(
            {
                "tick": tick,
                "entry_Values_consumed_without_final_output": len(released),
                "of_those_in_D7_payload": len(released & d7_payload),
                "no_later_native_payload_reads": len(apparently_free),
            }
        )
    return {
        "header_words": header,
        "first_last_D7_stage": [min(s[0] for s in staged), max(s[0] for s in staged)],
        "first_last_D7_gather": [first, last],
        "D7_statically_read_load_lane_patterns": dict(ports),
        "early_capture_relaxation": {
            "aligned_windows_placed": captured,
            "before_D7_query_epoch": sum(n for tick, n in capture_clocks.items() if tick < first),
            "during_D7_query_epoch": sum(n for tick, n in capture_clocks.items() if first <= tick <= last),
            "after_D7_query_epoch": sum(n for tick, n in capture_clocks.items() if tick > last),
        },
        "entries_loaded_latest_tick": max(max(ticks) for ticks in entry_reads.values()),
        "all_contiguous_Tree_placements": len(options),
        "no_live_original_overlap_during_D7_queries": len(compatible),
        "compatible_placements_with_all_old_scratch_sources": sum(
            not p["old_8word_sources_that_fail"] for p in compatible
        ),
        "best_fixed_binding": best,
        "exact_source_band": options[FIRST_NODE],
        "slid_source_band": options[120],
        "first_final_Values_tick": min(final.values()),
        "last_final_Values_tick": max(final.values()),
        "phase": phase,
        "H860_LOAD_vacancies_after_last_D7_gather": sum(
            2 - len(bundle.get("load", ())) for bundle in tape[last + 1 : 860]
        ),
        "H860_STORE_vacancies_after_last_D7_gather": sum(
            2 - len(bundle.get("store", ())) for bundle in tape[last + 1 : 860]
        ),
        "native_scratch_live_word_peak": max(map(len, after)),
    }


def permutation_cycles():
    unseen = set(range(PACKED_WORDS))
    result = []
    while unseen:
        head = min(unseen)
        length, index = 0, head
        while index in unseen:
            unseen.remove(index)
            index = PERMUTATION[index]
            length += 1
        require(index == head, "table does not define a permutation")
        result.append(length)
    return sorted(result)


def restore_control(mask):
    # The forward and inverse use the same ABI-derived block addresses.
    block_pointers = 4
    raw = block_pointers + PACKED_WORDS // V
    placed = raw + PACKED_WORDS
    prefix = [
        {"load": [("const", 0, 4), ("const", 2, mask)]},
        {"load": [("load", 1, 0)]},
        *[{"flow": [("add_imm", block_pointers + b, 1, FIRST_NODE + V * b)]} for b in range(PACKED_WORDS // V)],
    ]

    def stage(reverse):
        moves = [
            ("^", placed + (old if reverse else new), raw + (new if reverse else old), 2)
            for old, new in enumerate(PERMUTATION)
        ]
        loads = [("vload", raw + V * b, block_pointers + b) for b in range(PACKED_WORDS // V)]
        stores = [("vstore", block_pointers + b, placed + V * b) for b in range(PACKED_WORDS // V)]
        return [
            *({"load": loads[i : i + 2]} for i in range(0, len(loads), 2)),
            *({"alu": moves[i : i + 12]} for i in range(0, len(moves), 12)),
            *({"store": stores[i : i + 2]} for i in range(0, len(stores), 2)),
        ]

    forward, inverse = stage(False), stage(True)
    tape = [*prefix, *forward, *inverse]
    for header in (7, 8):
        words, _, values = entry(header)
        abstract_entry = list(map(constant, words)) + [Word(origin=i) for i in range(header, values + COUNT)]
        memory = abstract_entry.copy()
        scratch = [constant(0)] * N
        for tick, bundle in enumerate(tape):
            commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
            if tick + 1 == len(prefix) + len(forward):
                expected = expected_words(range(TREE_WORDS), 0)
                base = header + FIRST_NODE
                require(
                    memory[base : base + PACKED_WORDS] == [Word(origin=header + i, mask=mask) for i in expected],
                    "forward permutation lost original data",
                )
        require(memory == abstract_entry, "inverse permutation does not symbolically preserve the frame")
        for seed in (123, 9241):
            rng = random.Random(seed)
            image = [*words, *(rng.getrandbits(32) for _ in range(values + COUNT - header))]
            machine = isa.Machine(image, tape, isa.DebugInfo({}), n_cores=1)
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            require(machine.mem == image, "full-width physical permutation did not restore its input")
    return {
        "source_scratch_extent": placed + PACKED_WORDS,
        "cycles": len(tape),
        "forward_inverse_ALU_issues": [384, 384],
        "forward_inverse_data_LOAD_issues": [48, 48],
        "forward_inverse_STORE_issues": [48, 48],
        "paid_setup_FLOW_issues": 48,
        "paid_setup_LOAD_issues": 3,
        "XOR_mask": mask,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native_883", type=Path)
    parser.add_argument("--emit", type=Path, help="new path for the verified affine overlay tape")
    args = parser.parse_args()
    tape = program(args.native_883, PINNED["native"])
    after = live_out(tape)
    tree_reads = native_events(tape, 7, after)[3]
    print(
        json.dumps(
            {
                "source_883_digest": PINNED["native"],
                "permutation_cycles": permutation_cycles(),
                "restore_only_native": retain.run(tape, entry, keep=45),
                "affine_hybrid": overlay.run(
                    tape,
                    entry,
                    after,
                    tree_reads,
                    affine=True,
                    spill_count=6,
                    spill_offset=64,
                    keep_fringe=False,
                    emit=args.emit,
                ),
                "affine_with_fringe": overlay.run(tape, entry, after, tree_reads, affine=True, spill_count=6),
                "direct_hybrid": overlay.run(tape, entry, after, tree_reads, affine=False, spill_count=8),
                "native": [ledger(tape, header, after) for header in (7, 8)],
                "independent_permutation_controls": [restore_control(mask) for mask in (0, XOR_MASK)],
            },
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
