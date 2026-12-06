"""Replay original and narrower scratch-word materializations on archived tapes."""

import argparse
from dataclasses import asdict
import gzip
import json
from pathlib import Path

from scripts.research.core_guided_retiming import ExtendedHeader, check_frame
from scripts.research.scratch_lane_calendar import issue_counts, solve
from scripts.research.scratch_lane_materialization import LaneMaterializations
from scripts.research.scratch_order_cut import straight_line_slot_effects, tape_key
from verification.memory_alias import MemLayout


def split_guard(tape):
    """Recover a common prefix and two linear continuations from an existing guard."""
    guards = [(tick, slot) for tick, row in enumerate(tape) for slot in row.get("flow", ()) if slot[0] == "cond_jump"]
    if len(guards) != 1:
        raise ValueError("expected one conditional jump")
    ((tick, (_, condition, target)),) = guards
    if not tick < target - 1 < len(tape) - 1 or tape[target - 1].get("flow") != [["jump", len(tape)]]:
        raise ValueError("expected two straight-line continuations with an exit jump")
    if any(slot[0] == "jump" and pc != target - 1 for pc, row in enumerate(tape) for slot in row.get("flow", ())):
        raise ValueError("unexpected jump inside a guarded path")
    # Keep the complete transfer bundle fixed. Its predicate and co-issued
    # operands read the pre-commit state, even when this bundle overwrites them.
    prefix = tape[:tick]
    guard_data = {engine: slots for engine, slots in tape[tick].items() if engine != "flow"}
    paths = [guard_data, *tape[tick + 1 : target]], [guard_data, *tape[target:]]

    live_out = {condition}
    for path in paths:
        written = set()
        for row in path:
            pending = set()
            for engine, slots in row.items():
                for slot in slots:
                    if slot[0] == "jump":
                        continue
                    writes, reads = straight_line_slot_effects(engine, slot)
                    live_out.update(
                        word for start, width in reads for word in range(start, start + width) if word not in written
                    )
                    pending.update(word for start, width in writes for word in range(start, start + width))
            written.update(pending)
    return prefix, sorted(live_out)


def study(tape, *, guarded, budget, seeds):
    if guarded:
        prefix, terminal = split_guard(tape)
    else:
        prefix, terminal = tape, ()
    plan = LaneMaterializations(prefix, terminal_words=terminal)
    groups = plan.discover()
    paths = (MemLayout(10, 256, 16), ExtendedHeader(10, 256, 16))
    receipts = {}
    best = None
    for recolor in (False, True):
        for mode in ("original", "forced", "open"):
            result, code = solve(plan, groups, mode, budget=budget, recolor=recolor)
            row = asdict(result)
            receipts["recolor" if recolor else "fixed", mode] = row
            if code is None:
                continue
            if guarded:
                if len(code) != len(prefix):
                    raise ValueError("prefix layout must keep the control transfer clock")
                code = [*code, *tape[len(prefix) :]]
            row.update(
                tape_sha256=tape_key(code),
                static_issues=issue_counts(code),
                replay=[case for layout in paths for case in check_frame(code, layout, seeds)],
            )
            if recolor and mode == "open":
                best = code
    return best, {
        "source_sha256": tape_key(tape),
        "live_out_words": len(terminal),
        "candidate_group_count": len(groups),
        "candidates": [
            {"broadcast": group.broadcast, "source": group.source, "lanes": group.lanes} for group in groups
        ],
        "calendars": {f"{scope}/{mode}": row for (scope, mode), row in receipts.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--guarded", action="store_true")
    parser.add_argument("--deterministic-time", type=float, default=0.1)
    args = parser.parse_args()
    raw = args.tape.read_bytes()
    tape = json.loads(gzip.decompress(raw) if args.tape.suffix == ".gz" else raw)
    code, receipt = study(
        tape,
        guarded=args.guarded,
        budget=args.deterministic_time,
        seeds=[1, 3, 7, 11, 67, 123, 1024, 8931, 9241],
    )
    args.output.mkdir()
    (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    if code is not None:
        (args.output / "instructions.json.gz").write_bytes(
            gzip.compress(json.dumps(code, separators=(",", ":")).encode(), mtime=0)
        )


if __name__ == "__main__":
    main()
