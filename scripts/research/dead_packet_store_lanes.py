"""Remove pure producers whose physical results cannot reach an observed word."""

import argparse
from collections import defaultdict
from copy import deepcopy
from itertools import groupby
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.reduced_ladder import tape_sha
from scripts.research.affine_select_repack import issue, layouts, read_json
from scripts.research.constant_issue_repair import checked_ops
from scripts.research.prefix_slice import _image
from scripts.research.public_batch_slice import word_effects
from solver.memory_contract.benchmark import perfect_tree_shape, require_matching_shape
from upstream.tests import frozen_problem as frozen
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.packet_layout_frame import validate_straight_line_tape

TOTAL_ALU = {"+", "-", "*", "^", "|", "&", "<", "=="}
TOTAL_PRODUCERS = {
    "alu": TOTAL_ALU,
    "valu": TOTAL_ALU | {"vbroadcast", "multiply_add"},
    "flow": {"add_imm", "select", "vselect"},
    "load": {"const"},
}


def payload_producers(ops):
    """Reach original scalar writers by word, observing read-before-write bundle semantics."""
    last, eligible, stores = {}, set(), set()
    for _, group in groupby(ops, key=lambda op: op.cycle):
        batch = list(group)
        for op in batch:
            payload = op.slot[2] if op.engine == "store" and op.slot[0] == "vstore" else None
            for word in op.reads:
                writer = last.get(word)
                if payload is not None and word != op.slot[1] and payload <= word < payload + 8:
                    stores.add(writer)
                else:
                    eligible.discard(writer)
        for op in batch:
            if op.engine == "alu" and op.slot[0] in TOTAL_ALU:
                eligible.add(op.index)
            for w in op.writes:
                last[w] = op.index
    return eligible & stores


def address_word(op):
    if op.engine == "store":
        return op.slot[1]
    if op.engine == "load" and op.slot[0] != "const":
        return op.slot[2] + (op.slot[3] if op.slot[0] == "load_offset" else 0)
    return None


def observable(word, header, values_only):
    return not (values_only and header[5] <= word < header[6])


def sampled_dead(tape, ops, candidates, seed):
    """Pre-screen by provenance of concrete words; symbolic verification decides acceptance."""
    memory, _ = _image(tape, seed)
    machine = frozen.Machine(memory, [], frozen.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    core = machine.cores[0]
    ids = {op_id: 1 << i for i, op_id in enumerate(sorted(candidates))}
    taints, required = {}, 0
    for tick, group in groupby(ops, key=lambda op: op.cycle):
        updates = {}
        for op in group:
            pointer = address_word(op)
            if pointer is not None:
                required |= taints.get(("scratch", pointer), 0)
            for target, dependencies in word_effects(op.engine, op.slot, core.scratch):
                bits = ids.get(op.index, 0)
                for source in dependencies:
                    bits |= taints.get(source, 0)
                updates[target] = bits
        try:
            machine.step(tape["instrs"][tick], core)
        except IndexError as exc:
            raise ValueError(f"sampled memory access out of bounds at bundle {tick}") from exc
        taints.update(updates)
    for (kind, word), bits in taints.items():
        if kind == "memory" and observable(word, memory, tape.get("values_only") is True):
            required |= bits
    return {i for i, mask in ids.items() if not required & mask}


def possibly_trapping_load(batch, memory, scratch):
    for op in batch:
        if op.engine != "load" or (pointer := address_word(op)) is None:
            continue
        # Memory is guaranteed up to the end of the values array on both ABIs.
        # A vector access uses the unwrapped base + lane as a list index.
        addresses = memory.possible.get(scratch[pointer])
        width = VLEN if op.slot[0] == "vload" else 1
        if not addresses or any(not 0 <= address <= memory.end - width for address in addresses):
            return True
    return False


def state(ops, terms, header, *, trap_checkpoints=None):
    """Replay memory and the address trace, optionally recording the state at possible traps."""
    memory = _WrittenMemory(terms, header)
    scratch = [terms.const(0)] * SCRATCH_SIZE
    events = []
    for tick, group in groupby(ops, key=lambda op: op.cycle):
        batch = list(group)
        events.extend((tick, op.engine, op.slot[0], scratch[w]) for op in batch if (w := address_word(op)) is not None)
        if trap_checkpoints is not None and possibly_trapping_load(batch, memory, scratch):
            trap_checkpoints[tick] = memory.words.copy()
        issue(terms, memory, scratch, batch)
    return memory, events


def symbolic_dead(tape, ops, candidates, layout):
    """Give each proposed result its own arbitrary word and follow symbolic terms to observations."""
    terms = AliasTerms()
    header = layout.header()
    memory = _WrittenMemory(terms, header)
    scratch = [terms.const(0)] * SCRATCH_SIZE
    roots, tags = set(), {}
    for _, group in groupby(ops, key=lambda op: op.cycle):
        batch = list(group)
        roots.update(scratch[w] for op in batch if (w := address_word(op)) is not None)
        if possibly_trapping_load(batch, memory, scratch):
            # Faulting loads prevent the entire bundle from committing. Every
            # previously committed word is observable, even a disposable index.
            roots.update(memory.words.values())
        issue(terms, memory, scratch, batch)
        for op in batch:
            if op.index in candidates:
                for lane, word in enumerate(op.writes):
                    label = terms.live_in(op.index, lane)
                    scratch[word] = label
                    tags[label] = op.index
    roots.update(memory.words[w] for w in memory.written if observable(w, header, tape.get("values_only") is True))
    seen, pending = set(), list(roots)
    while pending:
        term = pending.pop()
        if term in seen:
            continue
        seen.add(term)
        expression = terms.defs[term]
        if expression[0] not in ("const", "live_in"):
            pending.extend(expression[1:])
    return candidates - {tags[label] for label in seen & tags.keys()}


def verify(tape, original, revised):
    """Check addresses, committed memory at possible traps and protected final words."""
    answers = []
    for layout in layouts(tape, require_complete=True):
        terms = AliasTerms()
        header = layout.header()
        checkpoints, revised_checkpoints = {}, {}
        before, events = state(original, terms, header, trap_checkpoints=checkpoints)
        after, alternate = state(revised, terms, header, trap_checkpoints=revised_checkpoints)
        if events != alternate or before.written != after.written:
            raise ValueError("symbolic memory addresses or write footprint changed")
        if checkpoints != revised_checkpoints:
            raise ValueError("committed memory before a potentially trapping load changed")
        changed = [w for w in before.written if before.words[w] != after.words[w]]
        if any(observable(w, header, tape.get("values_only") is True) for w in changed):
            raise ValueError("symbolic protected output changed")
        answers.append(
            dict(
                header_words=layout.forest_p,
                memory_events=len(events),
                possible_trap_bundles=len(checkpoints),
                written=len(before.written),
                changed=len(changed),
            )
        )
    return answers


def check_tape_metadata(tape):
    options = tape.get("run_options")
    if options is not None and not isinstance(options, dict):
        raise ValueError("physical tape run_options must be an object")
    for metadata in (tape, options or {}):
        if metadata.get("subprogram") is not None or any(
            metadata.get(key)
            for key in ("subprogram_json", "subprogram_live_ins", "subprogram_live_outs", "live_ins", "live_outs")
        ):
            raise ValueError("subprogram scratch boundaries are outside the whole-kernel proof")
    frozen_layout, _ = layouts(tape, require_complete=True)
    expected = perfect_tree_shape(frozen_layout.forest_height, frozen_layout.batch_size, frozen_layout.rounds)
    require_matching_shape(expected, tape, "physical tape")
    require_matching_shape(expected, options or {}, "physical tape run_options")


def lower(tape, *, transitive=False):
    check_tape_metadata(tape)
    validate_straight_line_tape(tape["instrs"])
    original = checked_ops(tape)
    # The original study seeded this from scalar scratch writes read directly
    # by a VSTORE. Whole-tape liveness can also retire their ancestors, including
    # producers that first feed a vector selection or an unobserved reload.
    candidates = (
        {op.index for op in original if op.slot[0] in TOTAL_PRODUCERS.get(op.engine, ())}
        if transitive
        else payload_producers(original)
    )
    dead = set(candidates)
    for seed in (123, 9241):
        dead &= sampled_dead(tape, original, dead, seed)
    for layout in layouts(tape, require_complete=True):
        if dead:
            dead = symbolic_dead(tape, original, dead, layout)
    # Keep originally occupied ticks occupied so the calendar stays directly comparable.
    for _, batch in groupby(original, key=lambda op: op.cycle):
        indices = [op.index for op in batch]
        if all(i in dead for i in indices):
            dead.discard(indices[0])
    result = deepcopy(tape)
    rows = defaultdict(list)
    for op in original:
        if op.index in dead:
            rows[(op.cycle, op.engine)].append(tuple(op.slot))
    for (tick, engine), removed in rows.items():
        kept = result["instrs"][tick][engine]
        for slot in removed:
            kept.remove(list(slot))
        if not kept:
            del result["instrs"][tick][engine]
        if not result["instrs"][tick]:
            raise ValueError("removal would empty a previously executed bundle")
    proof = verify(tape, original, checked_ops(result))
    if dead:
        result.pop("physical_postpass", None)
    return result, dict(
        candidates=len(candidates), retired=len(dead), original=tape_sha(tape), result=tape_sha(result), proof=proof
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--transitive", action="store_true", help="Consider all pure scratch producers")
    parser.add_argument(
        "--allow-unsupported", action="store_true", help="Report an unsupported proof shape and keep the input"
    )
    args = parser.parse_args()
    tape = read_json(args.source)
    try:
        result, report = lower(tape, transitive=args.transitive)
    except ValueError as exc:
        if not args.allow_unsupported:
            raise
        result, report = tape, {"retired": 0, "skipped": str(exc)}
    with args.output.open("x") as stream:
        json.dump(result, stream, separators=(",", ":"))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
