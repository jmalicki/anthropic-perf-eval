"""Find original memory ranges whose contents can be restored from existing packet words."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from scripts.research.frame_provenance import N, V, Word, bundle_effect, commit, constant, runs

TAPE_SHA = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
SSA_SHA = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"


def minimum_reads(copies, width, limit):
    """Minimum width-w reads of a bounded contiguous store covering these addresses."""
    starts = []
    for addr in sorted(set(copies)):
        if not 0 <= addr < limit or width > limit:
            raise ValueError("copy outside backing store")
        if not starts or addr >= starts[-1] + width:
            # Rightmost legal start covering the first uncovered address dominates all earlier starts.
            starts.append(min(addr, limit - width))
    return starts


def existing_copies(memory, tree, slab):
    out = defaultdict(set)
    for offset, value in enumerate(memory[slab:]):
        if value.origin is not None and tree <= value.origin < slab:
            out[value.origin - tree].add((offset, value.mask))
    return out


def inspect(tape, header, first, last):
    tree, slab, values = header[4:7]
    # Only the declared arrays are accessible in this proof.
    memory = [constant(v) for v in header] + [Word(origin=i) for i in range(tree, values + header[2])]
    scratch = [constant(0)] * N
    candidates = {}
    accessed = set()
    for tick, bundle in enumerate(tape[: last + 1]):
        event = bundle_effect(bundle, scratch, memory, tick=tick)
        commit(event, scratch, memory)
        if tick == first - 1:
            candidates = {
                i: pairs
                for i, pairs in existing_copies(memory, tree, slab).items()
                if memory[tree + i] == Word(origin=tree + i)
            }
            for r in range(32):
                for j, node in enumerate((63 + 2 * r, 64 + 2 * r, 31 + r)):
                    if memory[slab + 24 + 3 * r + j] != Word(origin=tree + node, mask=0xB55A4F09):
                        raise ValueError("unexpected original packet payload before first lookup")
        if tick < first:
            continue
        accessed.update(event.reads | event.stores)
        # A copy pair tracks its physical backing address AND its XOR relation.
        # Only a write to that backing can invalidate it.
        if any(i >= slab for i in event.stores):
            now = existing_copies(memory, tree, slab)
            candidates = {i: c & now.get(i, set()) for i, c in candidates.items()}
    slots = {i: pairs for i, pairs in candidates.items() if pairs and tree + i not in accessed}
    # Unique backing in this measured graph. Refuse to optimize a multi-copy choice by accident.
    if any(len(pairs) != 1 for pairs in slots.values()):
        raise ValueError("multiple simultaneous copies require joint backing selection")
    return {i: next(iter(pairs)) for i, pairs in slots.items()}


def compare(slots, width, slab_size):
    options = []
    for lo, hi in runs(slots):
        for base in range(lo, hi - width + 1):
            copies = [slots[pos] for pos in range(base, base + width)]
            starts = minimum_reads([offset for offset, _ in copies], V, slab_size)
            options.append((len(starts), base, starts, copies))
    if not options:
        return {"words": width, "candidate_windows": 0}
    count, base, starts, copies = min(options)
    return {
        "words": width,
        "candidate_windows": len(options),
        "tree_offset": base,
        "minimum_backing_reads": count,
        "read_starts": starts,
        "xor_masks": dict(Counter(mask for _, mask in copies)),
    }


def affine_record_placement(slots, rows, fields, slab_size):
    """Optimize one changed binary address weight against dense consecutive records."""
    if rows < 2 or rows & (rows - 1) or fields < 1:
        raise ValueError("expected a power-of-two row count and positive record size")
    row_starts = {p for p in slots if all(p + k in slots for k in range(fields))}
    dense_offsets = [fields * r for r in range(rows)]
    dense = [base for base in row_starts if all(base + k in row_starts for k in dense_offsets)]
    if dense:
        raise ValueError("dense records already fit; this experiment targets a fragmented lease")
    layouts = 0
    best = None
    for bit in range(rows.bit_length() - 1):
        digit = 1 << bit
        # The two halves have identical offsets except for the coefficient on this bit.
        offsets = [k for r, k in enumerate(dense_offsets) if not r & digit]
        bases = [b for b in sorted(row_starts) if all(b + k in row_starts for k in offsets)]
        half = {b: {b + k + f for k in offsets for f in range(fields)} for b in bases}
        for base in bases:
            for other in bases:
                if half[base] & half[other]:
                    continue
                layouts += 1
                words = sorted(half[base] | half[other])
                starts = minimum_reads([slots[pos][0] for pos in words], V, slab_size)
                weight = other - base
                score = len(starts), abs(weight - fields * digit), base, bit, weight
                if best is None or score < best[0]:
                    best = score, words, starts
    if best is None:
        return {"dense_layouts": 0, "one_weight_layouts": 0}
    (count, _, base, bit, weight), words, starts = best
    return {
        "rows": rows,
        "fields": fields,
        "dense_layouts": 0,
        "one_weight_layouts": layouts,
        "changed_bit": bit,
        "new_weight": weight,
        "dense_weight": fields * (1 << bit),
        "base": base,
        "tree_words": runs(words),
        "minimum_backing_reads": count,
        "backing_read_starts": starts,
        "xor_masks": dict(Counter(slots[p][1] for p in words)),
    }


def load_study(archive):
    kernel = json.loads((archive / "native.kernel.json").read_bytes())
    for key, value in {"forest_height": 10, "batch_size": 256, "rounds": 16, "values_only": True}.items():
        if type(kernel.get(key)) is not type(value) or kernel[key] != value:
            raise ValueError(f"unexpected kernel metadata {key}")
    tape = kernel["instrs"]
    if sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest() != TAPE_SHA:
        raise ValueError("unexpected tape")
    data = (archive / "native.ssa.json").read_bytes()
    if sha256(data).hexdigest() != SSA_SHA:
        raise ValueError("unexpected source schedule")
    ops = json.loads(data)["ssa_ops"]
    lookups = [
        op["cycle"]
        for op in ops
        if op["opcode"] == "vload" and op["source_info"]["round"] == 5 and op["source_info"]["phase"] == "tree_access"
    ]
    if len(lookups) != 256:
        raise ValueError(f"unexpected packet count {len(lookups)}")
    first, last = min(lookups), max(lookups)
    by_layout = []
    for tree in (7, 8):
        slab = tree + 2047
        header = [16, 2047, 256, 10, tree, slab, slab + 256]
        if tree == 8:
            header.append(slab + 512)
        by_layout.append(inspect(tape, header, first, last))
    if by_layout[0] != by_layout[1]:
        raise ValueError("different recovery map across ABI layouts")
    slots = by_layout[0]
    report = dict(
        tape_sha256=TAPE_SHA,
        ssa_sha256=SSA_SHA,
        headers=[7, 8],
        lookup_count=len(lookups),
        first_lookup=first,
        last_lookup=last,
        recoverable_words=len(slots),
        ranges=runs(slots),
        windows=[compare(slots, k, 512) for k in (120, 128, 224)],
        placement=affine_record_placement(slots, 32, 7, 512),
    )
    report["placement_backing"] = {
        word: slots[word] for lo, hi in report["placement"]["tree_words"] for word in range(lo, hi)
    }
    return kernel, report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive", type=Path)
    _, report = load_study(ap.parse_args().archive)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
