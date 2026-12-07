"""Exercise forged provenance and protected padding against the real split arm."""

import argparse
from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path

import problem
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.frozen_region import straight_line_slot_effects
from upstream.tests import frozen_problem

from consumer import WIDTH
from pure_replay import MUTABLE_TREE_WORDS
from stage_check import checked_source_audit, verify_stage


def must_refuse(source, tape, proof, links, reason):
    try:
        verify_stage(source, tape, proof, links)
    except ValueError as error:
        if reason in str(error):
            return
        raise
    raise ValueError(f"stage verifier accepted a negative: {reason}")


def protected_padding(tape, proof):
    """Forward one observed D3 padding value to the first protected Tree word."""
    last_use = defaultdict(lambda: -1)
    for tick, bundle in enumerate(tape):
        for engine, slots in bundle.items():
            for slot in slots:
                writes, reads = straight_line_slot_effects(engine, slot)
                for base, width in (*writes, *reads):
                    for word in range(base, base + width):
                        last_use[word] = tick
    for _, ref, role in reversed(proof["retained"]):
        if role != "d3":
            continue
        tick, engine, lane = ref
        opcode, dest, _ = tape[tick][engine][lane]
        assert opcode == "vload"
        dead = [
            word
            for word in range(WIDTH, problem.SCRATCH_SIZE)
            if last_use[word] <= tick and word not in range(dest, dest + WIDTH)
        ]
        if len(dead) >= 2:
            held, mask = dead[:2]
            break
    else:
        raise ValueError("no two dead scratch words at a fixture D3 load")
    proof = deepcopy(proof)
    for _, result, _ in proof["retained"]:
        if result[0] > tick:
            result[0] += 2
    for stage in proof["stages"]:
        if stage["result"][0] > tick:
            stage["result"][0] += 2
    # There are no later original uses of the two spare words. Setting the
    # sign bit makes the difference from a benchmark Tree value observable.
    corrupt = [
        *tape[: tick + 1],
        {"load": [["const", mask, 0x80000000]]},
        {"alu": [["|", held, dest + WIDTH - 1, mask]]},
        *tape[tick + 1 :],
        {"load": [["const", 0, 0]]},
        {"load": [["vload", 0, 0]]},
        {"flow": [["add_imm", 0, 4, MUTABLE_TREE_WORDS]]},
        {"store": [["store", 0, held]]},
    ]
    return corrupt, proof


def forged_role_audit(audit):
    forged = deepcopy(audit)
    d3 = next(link for link in forged[1] if link[2] == "d3")
    d5 = next(link for link in forged[1] if link[2] == "d5")
    d3[2], d5[2] = d5[2], d3[2]
    return forged


def check(source, audit, tape, proof):
    if instruction_digest(source) != proof["source_sha256"] or instruction_digest(tape) != proof["tape_sha256"]:
        raise ValueError("negative controls need their genuine split source and stage tape")
    links, audit_sha256 = checked_source_audit(source, audit)
    try:
        checked_source_audit(source, forged_role_audit(audit))
    except ValueError as error:
        if str(error) != "tagged source audit differs from the pinned provenance":
            raise
    else:
        raise ValueError("stage verifier accepted swapped D3/D5 roles on the genuine source")

    stripped = {**proof, "stage_captures": None, "stages": []}
    must_refuse(source, tape, stripped, links, "stage provenance is missing")
    partial = deepcopy(proof)
    partial["stages"][0]["rows"][0]["old_payload_sources"].reverse()
    must_refuse(source, tape, partial, links, "changes an original reaching payload word")
    partial = deepcopy(proof)
    partial["stages"][0]["rows"].pop()
    must_refuse(source, tape, partial, links, "stage manifest")

    corrupt, remapped = protected_padding(tape, proof)
    must_refuse(source, corrupt, remapped, links, "stage padding reaches a physical observer")
    changes = []
    for abi in (problem, frozen_problem):
        tree = abi.Tree(10, [3] * 2047)
        inputs = abi.Input([0] * 256, [5] * 256, 16)
        memory = abi.build_mem_image(tree, inputs)
        machine = abi.Machine(memory.copy(), corrupt, abi.DebugInfo({}))
        machine.enable_pause = machine.enable_debug = False
        machine.run()
        word = memory[4] + MUTABLE_TREE_WORDS
        if memory[word] == machine.mem[word]:
            raise ValueError(f"negative does not change the protected word on {abi.__name__}")
        changes.append({"abi": abi.__name__, "word": word, "before": memory[word], "after": machine.mem[word]})
    return {
        "audit_sha256": audit_sha256,
        "swapped_d3_d5_roles": "tagged source audit differs from the pinned provenance",
        "stage_manifest_negatives": 3,
        "protected_padding": changes,
    }


def main():
    if not __debug__:
        raise SystemExit("verification requires Python assertions; run without -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("audit", type=Path)
    parser.add_argument("tape", type=Path)
    parser.add_argument("proof", type=Path)
    args = parser.parse_args()
    source, audit, tape, proof = (
        json.loads(path.read_bytes()) for path in (args.source, args.audit, args.tape, args.proof)
    )
    print(json.dumps(check(source, audit, tape, proof)))


if __name__ == "__main__":
    main()
