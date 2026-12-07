"""Emit and replay source-verified dispatches borrowing an existing full key.

This is an offline fixed-calendar experiment, not a compiler pass. All setup,
record loads, target preparation and case operations remain physically paid.
"""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from incremental_key import KERNEL_SHA, SSA_SHA, inspect
from packed_placement import Physical, SLOT_LIMITS, discover, plans, replay
from scripts.research.native_dispatch_pair import materialize
from verification.ssa_equivalence import Layout, recorded_shape


def offer(physical, placement, key_base):
    """Borrow a contiguous source key, preserving its defining instruction."""
    cut = placement.cut
    zero, mask, _, pointer, offset = range(placement.bases["scalars"], placement.bases["scalars"] + 5)
    table = placement.bases["table"]
    table_offset = placement.candidate["table_base_indices_relative"]
    setup = [
        {"load": [("const", zero, 0), ("const", pointer, 5)]},
        {"load": [("load", pointer, pointer), ("const", mask, 7)]},
        {"flow": [("add_imm", pointer, pointer, table_offset)]},
        {"load": [("vload", table, pointer)], "flow": [("add_imm", offset, pointer, 8)]},
        {"load": [("vload", table + 8, offset)], "flow": [("add_imm", offset, pointer, 16)]},
        {"load": [("vload", table + 16, offset)]},
    ]
    if table_offset == 0:
        del setup[2]
    scratch = {0: zero, 9: mask}

    def bind(logical, base, width):
        for lane in range(width):
            scratch[logical + lane] = base + lane

    bind(1, key_base, 8)
    bind(32, table, 24)
    bind(96, placement.bases["state"], 20)
    for lane in range(8):
        for field, name in enumerate(("left", "right", "root")):
            bind(64 + 3 * lane + field, placement.bases[name] + lane, 1)

    def rewrite(engine, slot):
        op, *values = slot
        if engine in ("alu", "valu") or op == "jump_indirect":
            values = [scratch[value] for value in values]
        elif engine == "load":
            values[0] = scratch[values[0]]
        return (op, *values)

    fragment = materialize(cut + len(setup), reverse_records=True)
    fragment = [
        {engine: [rewrite(engine, slot) for slot in slots] for engine, slots in bundle.items()} for bundle in fragment
    ]
    edits = {
        placement.select: (
            "vselect",
            placement.bases["left"],
            placement.predicate,
            placement.bases["left"],
            placement.bases["right"],
        )
    }
    for lane, (root, child) in enumerate(zip(placement.root_users, placement.child_users, strict=True)):
        for ref, old, new in (
            (root, placement.old_words[lane][0], placement.bases["root"] + lane),
            (child, placement.old_words[lane][1], placement.bases["left"] + lane),
        ):
            op, dest, a, b = physical.slot(ref)
            if op != "^" or (a == old) == (b == old):
                raise ValueError("original XOR operand binding changed")
            edits[ref] = (op, dest, new if a == old else a, new if b == old else b)

    output = []
    for cycle, bundle in enumerate(physical.tape):
        if cycle == cut:
            output.extend(setup + fragment)
        mapped = {}
        for engine, slots in bundle.items():
            for index, slot in enumerate(slots):
                ref = cycle, engine, index
                if ref in edits or ref not in placement.removed:
                    mapped.setdefault(engine, []).append(edits.get(ref, slot))
        output.append(mapped)
    if any(len(slots) > SLOT_LIMITS[engine] for bundle in output for engine, slots in bundle.items()):
        raise ValueError("issue capacity exceeded")
    return output


def build(physical, candidates):
    source = inspect(physical, candidates)
    output = []
    for candidate, row in zip(candidates, source["groups"], strict=True):
        for key in row["source_full_keys"]:
            if not key["placed_cuts"]:
                continue
            ref, base = tuple(key["writer"]), key["base"]
            old = physical.key_versions
            physical.key_versions = lambda _keys, _cover: [(base, (ref,) * 8)] * 3
            try:
                choices = list(plans(physical, candidate, Counter()))
            finally:
                physical.key_versions = old
            for placement in choices:
                if placement.cut in key["placed_cuts"] and ref not in placement.removed:
                    output.append((key, placement))
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("ssa", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tape-directory", type=Path)
    args = parser.parse_args()
    source_raw, kernel_raw = args.ssa.read_bytes(), args.kernel.read_bytes()
    if sha256(source_raw).hexdigest() != SSA_SHA or sha256(kernel_raw).hexdigest() != KERNEL_SHA:
        raise ValueError("unexpected source digests")
    source, kernel = json.loads(source_raw), json.loads(kernel_raw)
    shape = recorded_shape(source)
    if shape is None:
        raise ValueError("missing source shape")
    by_abi = [discover(source, Layout.from_params(*shape, upstream=flag))["records"] for flag in (False, True)]
    if by_abi[0] != by_abi[1]:
        raise ValueError("different ABI candidates")
    physical = Physical(source, kernel["instrs"])
    entries = []
    if args.tape_directory is not None:
        args.tape_directory.mkdir()
    for key, placement in build(physical, by_abi[0]):
        tape = offer(physical, placement, key["base"])
        encoded = json.dumps(tape, separators=(",", ":")).encode()
        if args.tape_directory is not None:
            with (args.tape_directory / f"offer-{len(entries):02}.json").open("xb") as out:
                out.write(encoded)
        entries.append(
            {
                "annotation": placement.candidate["annotation"],
                "cut": placement.cut,
                "key": key,
                "key_bases": [key["base"]],
                "table_base_indices_relative": placement.candidate["table_base_indices_relative"],
                "scratch_bases": placement.bases,
                "removed_source_slots": sorted(placement.removed),
                "child_select_source_tick": placement.select[0],
                "program_bundles": len(tape),
                "tape_sha256": sha256(encoded).hexdigest(),
                "replay": replay(kernel["instrs"], tape, shape),
            }
        )
    if not entries:
        raise ValueError("no borrowed-key placements")
    with args.out.open("x") as out:
        json.dump(
            {"source_sha256": SSA_SHA, "kernel_sha256": KERNEL_SHA, "entries": entries}, out, sort_keys=True, indent=2
        )
        out.write("\n")


if __name__ == "__main__":
    main()
