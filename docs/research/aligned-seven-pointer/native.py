"""Check unshifted full native tapes for reusable constant scratch words and vectors."""

from bisect import bisect_left
from collections import Counter, defaultdict
import argparse
import gzip
import json
from pathlib import Path
from hashlib import sha256

from producer import (
    HERE,
    ScratchLayout,
    _place,
    analyze_setup,
    extend,
    frozen_problem,
    layout_uses,
    problem,
    run,
    slot_effects,
    verify_reads,
    wire,
)


def common(code):
    left, _ = analyze_setup(code, 7, ticks=len(code), wordwise=True)
    right, _ = analyze_setup(code, 8, ticks=len(code), wordwise=True)
    signatures = {key: (a, right[key]) for key, a in left.items() if a is not None and right.get(key) is not None}
    layout = ScratchLayout(code, problem.SCRATCH_SIZE)
    refs, _, _ = layout_uses(layout)
    by_width = defaultdict(list)
    users = defaultdict(set)
    pending = {}
    active = {}
    previous = None
    candidates = []
    for k, (t, e, op, operands) in enumerate(layout.slots):
        if t != previous:
            active.update(pending)
            pending = {}
            previous = t
        writes, reads = slot_effects(e, op)
        for j, (base, width) in enumerate(reads, len(writes)):
            sources = [active.get(base + i) for i in range(width)]
            writers = {src[0] if src is not None else None for src in sources}
            for i, src in enumerate(sources):
                if src is not None:
                    writer, lane = src
                    # A whole operand must be rebound as a unit.
                    offset = lane - i if len(writers) == 1 else -1
                    users[writer].add((k, j, offset, width))
        for base, width in writes:
            key = tuple(signatures.get((refs[k], i)) for i in range(width))
            if None not in key and (e in ("alu", "valu", "flow") or op[0] == "const") and key in by_width:
                candidates.append((k, key))
            if width > 1 and None not in key:
                by_width[key].append((k, 0))
            for lane, sig in enumerate(key):
                pending[base + lane] = k, lane
                if sig is not None:
                    by_width[sig,].append((k, lane))
    assigned = {r: c.origin for r, c in layout.components.items()}
    occupied = [0] * problem.SCRATCH_SIZE
    for r, c in layout.components.items():
        _place(occupied, c, assigned[r])
    dropped = set()
    locked = set()
    for k, key in reversed(candidates):
        if k in locked:
            continue
        uses = [(reader, j, offset, width) for reader, j, offset, width in users[k] if reader not in dropped]
        if any(offset < 0 or offset + width > len(key) for _, _, offset, width in uses):
            continue
        alternatives = by_width[key]
        cutoff = bisect_left(alternatives, (k, 0))
        for other, delta in reversed(alternatives[:cutoff]):
            root = layout.slots[other][3][0][1] + delta
            if all(
                extend(
                    layout,
                    assigned,
                    occupied,
                    root + lane,
                    max(
                        [layout.last_read[root + lane]]
                        + [2 * refs[a][0] for a, _, start, width in uses if start <= lane < start + width]
                    ),
                )
                for lane in range(len(key))
            ):
                break
        else:
            continue
        dropped.add(k)
        locked.add(other)
        for a, j, offset, _ in uses:
            field, _, adj = layout.slots[a][3][j]
            layout.slots[a][3][j] = field, root + offset, adj
    layout.slots = [x for k, x in enumerate(layout.slots) if k not in dropped]
    out = layout.lower(assigned)
    report = verify_reads(code, out, {refs[k] for k in dropped}, signatures)
    report["removed"] = [dict(slot=refs[k], op=code[refs[k][0]][refs[k][1]][refs[k][2]]) for k in sorted(dropped)]
    return out, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-directory", type=Path)
    parser.add_argument("--joint-input", type=Path)
    args = parser.parse_args()
    if args.output_directory:
        args.output_directory.mkdir(exist_ok=False)
    results = {}
    inputs = {
        name: HERE.parent / "interleaved-pooled-retiming" / (name + ".json.gz")
        for name in ("dual16-887", "ordinary-883")
    }
    if args.joint_input:
        inputs["ordered-seven"] = args.joint_input
    for name, path in inputs.items():
        tape = json.loads(gzip.decompress(path.read_bytes()))
        if isinstance(tape, dict):
            tape = tape["instrs"]
        out, report = common(tape)
        report["resource"] = dict(Counter(e for b in out for e, slots in b.items() for _ in slots))
        report["replay"] = [run(m, out, s) for m in (problem, frozen_problem) for s in (1, 67, 123, 9241)]
        report["digest"] = sha256(wire(out)).hexdigest()
        report["source"] = sha256(wire(tape)).hexdigest()
        if args.output_directory:
            (args.output_directory / (name + ".json.gz")).write_bytes(gzip.compress(wire(out), mtime=0))
        results[name] = report
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
