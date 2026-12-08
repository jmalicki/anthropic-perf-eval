"""Compute a necessary scratch-transport cut for paired R7 stores on the 912 tape."""

import itertools
import json
import sys
from pathlib import Path

if not __debug__:
    raise SystemExit("verification requires Python assertions; run without -O")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from versions import VersionProgram


def inspect(tape):
    program = VersionProgram(tape, 1536)
    writers = {
        w: (key, lane)
        for key, op in program.instructions.items()
        for operand in op.operands
        if operand.write
        for lane, w in enumerate(operand.words)
    }
    rows = set()
    for op in program.instructions.values():
        if op.slot[0] == "store":
            key, lane = writers.get(op.word(2), (None, None))
            if lane == 3 and program.instructions[key].slot[0] == "vload":
                rows.add(key)
    assert len(rows) == 256
    fields = {program.instructions[key].word(1, j): (key, j) for key in rows for j in (0, 1)}
    program.mask_dead_reads()
    used = set()
    cut = []
    for key, op in program.instructions.items():
        if op.slot[0] != "vselect":
            continue
        arms = [
            [(lane, *fields[w]) for lane, w in enumerate(operand.words) if w in fields]
            for operand in op.operands
            if operand.field in (3, 4)
        ]
        if not any(arms):
            continue
        first, second = arms
        assert len(first) == len(second) == 4
        lanes = [lane for lane, _, _ in first]
        assert lanes in ([0, 2, 4, 6], [1, 3, 5, 7])
        assert second == [(lane, row, 1) for lane, row, _ in first]
        assert all(field == 0 for _, _, field in first)
        clocks = [row[0] for _, row, _ in first]
        assert all(a < b for a, b in zip(clocks, clocks[1:])) and max(clocks) < key[0]
        for _, row, _ in first:
            assert row not in used
            used.add(row)
        cut.append((key, [r for _, r, _ in first]))
    assert used == rows and len(cut) == 64
    return cut


def minimum(late_fields=(5, 6)):
    best = 8
    # First arm base is zero. All starts with a free child word must be
    # at one of its two arm lane positions (less the field offset).
    # Relocating a row with neither match to private space is an optimistic
    # relaxation. Delta beyond +/-20 separates all touched intervals.
    for delta in range(-21, 22):
        live = {2 * i + off for i in range(4) for off in (0, delta)}
        if len(live) != 8:
            continue
        options = [{2 * i, 2 * i + delta - 1, 128 + 24 * i} for i in range(4)]
        for starts in itertools.product(*options):
            moves = 0
            for i, s in enumerate(starts):
                killed = {j for j in (0, 1, *late_fields) if any(t <= s + j < t + 8 for t in starts[i + 1 :])}
                moves += sum(j in killed or s + j != 2 * i + off for j, off in ((0, 0), (1, delta)))
                moves += sum(j in killed or s + j in live for j in late_fields)
            best = min(best, moves)
    return best


if __name__ == "__main__":
    from scripts.research.constant_issue_repair import instruction_digest

    tape = json.loads(Path(sys.argv[1]).read_text())
    digest = instruction_digest(tape)
    if digest != "6965cfe6ea0cfa51921e208c26c8bbc0a79957e97ca70ebc02e03a00f7db9cdd":
        raise SystemExit("physical tape differs from the pinned 912-cycle provenance")
    cuts = inspect(tape)
    per = minimum()
    assert minimum(()) == 0  # Original child-only D6 admits the unmodified packing.
    assert per == 6
    print(json.dumps(dict(digest=digest, min_words_per_quartet=per, total_required_words=per * len(cuts), groups=cuts)))
