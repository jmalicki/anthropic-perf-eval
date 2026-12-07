"""Remove scalar address additions whose store uses can read an earlier equal word."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from problem import SCRATCH_SIZE
from scripts.research.affine_select_repack import issue, layouts, phased_slots, read_json, verify_same_memory
from scripts.research.constant_splat_calendar import operations, source_slots
from scripts.research.physical_operand_sharing import instruction_sha
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.packet_layout_frame import validate_straight_line_tape


def equal_addresses(tape, rows):
    """Intersect physical address equalities over both header interpretations."""
    alternatives = {}
    for number, layout in enumerate(layouts(tape, require_complete=True)):
        terms = AliasTerms()
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * SCRATCH_SIZE
        for _, ops in rows:
            for op in ops:
                if op.engine != "store":
                    continue
                addr = op.slot[1]
                values = {i for i, term in enumerate(scratch) if i != addr and term == scratch[addr]}
                if number == 0:
                    alternatives[op.index] = values
                else:
                    alternatives[op.index] &= values
            issue(terms, memory, scratch, ops)
    return alternatives


def reaching_uses(rows, alternatives):
    writers = {}
    reads = defaultdict(set)
    at_store = {}
    for _, ops in rows:
        for op in ops:
            for word in op.reads:
                if word in writers:
                    reads[writers[word]].add(op.index)
            if op.engine == "store":
                at_store[op.index] = {w: writers[w] for w in alternatives[op.index] if w in writers}
        for op in ops:
            for word in op.writes:
                writers[word] = op.index
    return reads, at_store


def rewrite(tape, *, allow_any_producer=False):
    validate_straight_line_tape(tape["instrs"])
    ops = operations(source_slots(tape))
    rows = phased_slots(ops, [op.cycle for op in ops])
    choices = equal_addresses(tape, rows)
    reads, at_store = reaching_uses(rows, choices)
    deleted = set()
    replacements = {}
    # Earlier candidate writers have already had their own elimination decisions.
    for op in ops:
        if op.engine != "alu" or op.slot[0] != "+" or not reads[op.index]:
            continue
        dest = op.slot[1]
        changes = {}
        for index in sorted(reads[op.index]):
            user = ops[index]
            if user.engine != "store" or user.slot[1] != dest or dest in user.reads[1:]:
                break
            live = [
                word
                for word, writer in at_store[index].items()
                if writer not in deleted
                and ops[writer].cycle < op.cycle
                and (allow_any_producer or (ops[writer].engine == "alu" and ops[writer].slot[0] == "+"))
            ]
            if not live:
                break
            changes[index] = min(live)
        else:
            replacements.update(changes)
            deleted.add(op.index)

    bundles = [{} for _ in tape["instrs"]]
    for op in ops:
        if op.index in deleted:
            continue
        slot = list(op.slot)
        if op.index in replacements:
            slot[1] = replacements[op.index]
        bundles[op.cycle].setdefault(op.engine, []).append(slot)
    for b in bundles:
        if not b:
            b["alu"] = []
    output = tape | {"instrs": bundles}
    validate_straight_line_tape(output["instrs"])
    emitted = operations(source_slots(output))
    verify_same_memory(tape, emitted, [op.cycle for op in emitted], ops)
    report = {"rewritten_stores": len(replacements), "removed_address_adds": len(deleted)}
    if "physical_postpass" in output and instruction_sha(tape) != instruction_sha(output):
        report["parent_physical_postpass"] = output.pop("physical_postpass")
        report["parent_instruction_sha256"] = instruction_sha(tape)
        report["result_instruction_sha256"] = instruction_sha(output)
    return output, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--any-producer", action="store_true", help="also reuse earlier equal words from other producers"
    )
    args = parser.parse_args()
    output, report = rewrite(read_json(args.kernel), allow_any_producer=args.any_producer)
    with args.out.open("x") as stream:
        json.dump(output, stream)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
