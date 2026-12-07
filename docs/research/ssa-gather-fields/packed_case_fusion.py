"""Fuse a per-case result copy with a later scalar XOR in a placed lookup."""

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from packed_lookup import discover
from packed_placement import (
    KERNEL_SHA,
    SSA_SHA,
    WIDTH,
    Physical,
    PlacementError,
    compile_offer,
    plans,
    replay,
    require,
)
from scripts.inspect_schedule import slot_effects
from scripts.research.native_dispatch_pair import materialize_from_bits
from verification.ssa_equivalence import Layout, recorded_shape


@dataclass(frozen=True)
class Fusion:
    destinations: tuple
    input_words: tuple
    readers: dict
    strategy: str
    blocked_direct: tuple
    input_writers: tuple


def reader_with_moves(physical, ref, moves):
    """Apply source-version moves, preserving each contiguous operand's geometry."""
    slot = list(physical.slot(ref))
    writes, reads = slot_effects(ref[1], slot)
    if ref[1] == "store":
        first_read_field = 1
    elif writes:
        first_read_field = 2
    else:
        raise PlacementError("unsupported reader operand layout")
    for offset, (base, width) in enumerate(reads):
        field = first_read_field + offset
        original = base - slot[field]
        translated = [moves.get((word, physical.reaches(word, ref[0])), word) for word in range(base, base + width)]
        require(
            translated == list(range(translated[0], translated[0] + width)),
            "rebind would split a contiguous scratch operand",
        )
        slot[field] = translated[0] - original
    return tuple(slot)


def leased_words(placement):
    leases = {
        "table": 24,
        "root": WIDTH,
        "left": WIDTH,
        "right": WIDTH,
        "state": 20,
        "broadcast": WIDTH,
        "partial_key": WIDTH,
        "key": WIDTH,
        "scalars": 5,
    }
    words = set()
    for role, length in leases.items():
        words.update(range(placement.bases[role], placement.bases[role] + length))
    for base in placement.keys:
        words.update(range(base, base + WIDTH))
    return words


def fusion_plan(physical, placement):
    """Choose an old result port if legal, or a version-checked downstream rebind."""
    f, p = physical, placement
    old_dest, hash_inputs, input_writers, downstream = [], [], [], []
    removed = p.removed | set(p.root_users)
    for lane, ref in enumerate(p.root_users):
        op, dest, left, right = f.slot(ref)
        old_root = p.old_words[lane][0]
        require(op == "^" and (left == old_root) != (right == old_root), "root XOR port changed")
        hash_word = right if left == old_root else left
        producer = f.reaches(hash_word, ref[0])
        require(
            producer is not None and f.reaches(hash_word, p.cut) == producer, "hash input unavailable at case entry"
        )
        require(producer not in removed, "the proposed edit removes an input producer")
        uses = f.users[dest, ref]
        require(
            uses and all(use not in removed and use not in p.child_users for use in uses),
            "root XOR output reader is removed or already rewritten",
        )
        old_dest.append(dest)
        hash_inputs.append(hash_word)
        input_writers.append(producer)
        downstream.append(tuple(uses))
    require(len(set(old_dest)) == WIDTH, "XOR outputs share original scratch destinations")
    leased = leased_words(p)
    require(not (set(hash_inputs) & leased), "lookup setup clobbers a hash input")

    busy = f.blocked(removed)
    start = 4 * p.cut - 1

    def overlaps(word, uses):
        stop = 4 * max(ref[0] for ref in uses)
        return bool(busy[word] & ((1 << (stop + 1)) - (1 << start)))

    blocked_direct = tuple(
        word
        for word, uses in zip(old_dest, downstream, strict=True)
        if overlaps(word, uses) or word in leased or word in hash_inputs
    )
    if not blocked_direct:
        return Fusion(tuple(old_dest), tuple(hash_inputs), {}, "direct", blocked_direct, tuple(input_writers))

    root = p.bases["root"]
    dense = tuple(range(root, root + WIDTH))
    require(
        not any(overlaps(word, uses) for word, uses in zip(dense, downstream, strict=True)),
        "dense root plane not free until the downstream readers",
    )
    moves = {(word, ref): new for word, ref, new in zip(old_dest, p.root_users, dense, strict=True)}
    readers = {ref: reader_with_moves(f, ref, moves) for uses in downstream for ref in uses}
    return Fusion(dense, tuple(hash_inputs), readers, "dense-rebind", blocked_direct, tuple(input_writers))


def fuse_cases(physical, placement, trial, plan):
    """Rewrite the exact root copy in every case and delete its straight-line consumer."""
    f, p = physical, placement
    width = WIDTH
    fragment = materialize_from_bits()
    inserted = len(trial) - len(f.tape)
    fragment_pc = p.cut + inserted - len(fragment)
    fragment_end = p.cut + inserted
    require(fragment_pc > p.cut, "resident setup and cases not inserted at the declared cut")
    # Relative family locations come from the standard fragment's explicit
    # code shape. Every rewritten leaf is also checked against its expected
    # physical table field, independent of slot ordinal.
    first_case = next(i for i, b in enumerate(fragment) if len(b.get("alu", ())) == 6 and "flow" in b)
    root_plane = p.bases["root"]
    table = p.bases["table"]
    zero = p.bases["scalars"]
    changed = [dict(bundle) for bundle in trial]
    for family in range(width // 2):
        for index in range(width * width):
            pc = fragment_pc + first_case + family * width * width + index
            require(pc < fragment_end, "case extends beyond the fragment")
            slots = list(changed[pc]["alu"])
            for pair_lane, key in enumerate(divmod(index, width)):
                lane = 2 * family + pair_lane
                row = p.candidate["key_to_row"][key]
                old = ("+", root_plane + lane, table + 3 * row + 2, zero)
                matches = [i for i, slot in enumerate(slots) if tuple(slot) == old]
                require(len(matches) == 1, "case root copy does not match the proven key and table field")
                slots[matches[0]] = ("^", plan.destinations[lane], old[2], plan.input_words[lane])
            changed[pc]["alu"] = slots

    delete = set(p.root_users)
    for tick, bundle in enumerate(f.tape):
        pc = tick + (inserted if tick >= p.cut else 0)
        for engine, slots in bundle.items():
            live_positions = [
                (tick, engine, index)
                for index in range(len(slots))
                if (tick, engine, index) not in p.removed or (tick, engine, index) == p.select
            ]
            if not any(ref in delete or ref in plan.readers for ref in live_positions):
                continue
            current = trial[pc][engine]
            require(len(current) == len(live_positions), "forced tape and source slot map disagree")
            keep = [
                plan.readers.get(ref, slot)
                for ref, slot in zip(live_positions, current, strict=True)
                if ref not in delete
            ]
            if keep:
                changed[pc][engine] = keep
            else:
                del changed[pc][engine]
    return changed


def digest(tape):
    return sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--forced-tape", type=Path)
    args = parser.parse_args()
    source_bytes = args.source.read_bytes()
    kernel_bytes = args.kernel.read_bytes()
    require(sha256(source_bytes).hexdigest() == SSA_SHA, "unexpected SSA digest")
    require(sha256(kernel_bytes).hexdigest() == KERNEL_SHA, "unexpected kernel digest")
    source = json.loads(source_bytes)
    tape = json.loads(kernel_bytes)["instrs"]
    shape = recorded_shape(source)
    physical = Physical(source, tape)
    by_abi = [discover(source, Layout.from_params(*shape, upstream=u))["records"] for u in (False, True)]
    require(by_abi[0] == by_abi[1], "ABI-dependent lookup descriptors")

    offers = []
    for candidate in by_abi[0]:
        for placement in plans(physical, candidate, Counter()):
            trial = compile_offer(physical, placement)
            plan = fusion_plan(physical, placement)
            fused = fuse_cases(physical, placement, trial, plan)
            offers.append((placement, trial, plan, fused))
    require(offers, "no fixed-calendar placement to compare")
    for _, trial, _, fused in offers:
        require(len(fused) == len(trial), "fusion grows the case image")
    placement, trial, plan, fused = max(offers, key=lambda arm: (len(arm[0].removed), -arm[0].cut))
    base_rows = replay(tape, trial, shape)
    forced_rows = replay(tape, fused, shape)
    # Exact two-arm policy for this matched placement. Both arms use the
    # same case CFG and have now been physically replayed. Order by cycles,
    # then charge every executed issue.
    ranked = min(
        (("copy-then-xor", trial, base_rows), ("case-xor", fused, forced_rows)),
        key=lambda arm: (
            max(row["trial_cycles"] for row in arm[2]),
            sum(arm[2][0]["trial_issues"].values()),
        ),
    )
    if args.forced_tape is not None:
        with args.forced_tape.open("xb") as out:
            out.write(json.dumps(fused, separators=(",", ":")).encode())
    print(
        json.dumps(
            {
                "source_sha256": SSA_SHA,
                "kernel_sha256": KERNEL_SHA,
                "offers": [
                    {
                        "source": arm.candidate["annotation"],
                        "cut": arm.cut,
                        "strategy": binding.strategy,
                        "case_xor_sha256": digest(code),
                        "blocked_original_destinations": binding.blocked_direct,
                        "root_input_producers": binding.input_writers,
                        "root_input_words": binding.input_words,
                        "xor_destinations": binding.destinations,
                        "rebound_source_slots": [[ref, slot] for ref, slot in binding.readers.items()],
                    }
                    for arm, _, binding, code in offers
                ],
                "matched_source": placement.candidate["annotation"],
                "matched_strategy": plan.strategy,
                "unchanged": {"instrs_sha256": digest(trial), "replay": base_rows},
                "forced": {"instrs_sha256": digest(fused), "replay": forced_rows},
                "optional": {"selected": ranked[0], "instrs_sha256": digest(ranked[1])},
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
