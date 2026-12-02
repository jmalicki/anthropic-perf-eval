"""Assemble a statically certified partial restore for the mixed public cut."""

from dataclasses import dataclass
from scripts.research.cut_frame_effects import ENTRY, rebase, scratch_effects
from scripts.research.frame_provenance import bundle_effect, constant, entry_state, commit

RESTORE_STARTS = (14, 22, 30)
MASK_REGISTER = 944


@dataclass(frozen=True)
class RestorePlan:
    code: list
    roots: dict
    restored: tuple
    receipt: dict


def plan_restore(code, events, indices):
    """Decode retained late-table fields and coissue three in-place restore stores."""
    patched, metadata = rebase(code, indices, "immediate-base")
    scratch, memory = entry_state()
    writers = {}
    for tick, bundle in enumerate(code[: ENTRY + 1]):
        for engine, slots in bundle.items():
            for index, slot in enumerate(slots):
                for base, width in scratch_effects(engine, slot)[0]:
                    for lane in range(width):
                        writers[base + lane] = tick, engine, index, lane
        commit(events[tick], scratch, memory)
    mask = scratch[MASK_REGISTER].const
    if mask is None:
        raise ValueError("no invariant XOR mask at restore epoch")
    restored = tuple(word for start in RESTORE_STARTS for word in range(start, start + 8))
    if any(set(restored) & (e.reads | e.stores) for e in events[ENTRY + 1 :]):
        raise ValueError("original donor accesses restored words after the restore")
    if not set(restored) <= {word for e in events[:ENTRY] for word in e.definite}:
        raise ValueError("restore set includes words outside the proved clobber")
    source = {
        word: next((i for i, value in enumerate(scratch) if (value.origin, value.mask) == (word, mask)), None)
        for word in restored
    }
    if None in source.values():
        raise ValueError("missing reversible scratch source")
    occupied = {
        word + lane
        for bundle in patched[ENTRY:]
        for engine, slots in bundle.items()
        for slot in slots
        for ports in scratch_effects(engine, slot)
        for word, count in ports
        for lane in range(count)
    } | set(metadata["scratch"])
    free = set(range(len(scratch))) - occupied
    data = next(base for base in sorted(free) if set(range(base, base + len(restored))) <= free)
    free.difference_update(range(data, data + len(restored)))
    literal = []
    pointers = []
    pointer_roots = {}
    clobbers = set(metadata["scratch"]) | set(range(data, data + len(restored)))
    for start in RESTORE_STARTS:
        ptr = next((i for i, value in enumerate(scratch) if value.const == start and i not in clobbers), None)
        if ptr is None:
            ptr = min(free)
            free.remove(ptr)
            clobbers.add(ptr)
            literal.append(("const", ptr, start))
        else:
            pointer_roots[f"pointer_{start}"] = writers[ptr]
        pointers.append(ptr)
    decode = [("^", data + lane, source[word], MASK_REGISTER) for lane, word in enumerate(restored)]
    writes = [("vstore", ptr, data + 8 * i) for i, ptr in enumerate(pointers)]
    branch = patched[ENTRY + 1]
    insert = [
        {"alu": decode[:12], "load": literal[:2]},
        {"alu": decode[12:], "load": literal[2:], "store": writes[:1]},
        branch | {"store": writes[1:]},
    ]
    # Cross-check the exact abstract effect of the newly emitted instructions.
    for op, dest, source_reg, imm in patched[ENTRY]["flow"]:
        if op != "add_imm" or scratch[source_reg].const != 0:
            raise ValueError("late relocation base is not a proved literal")
        scratch[dest] = constant(imm)
    for offset, bundle in enumerate(insert, 1):
        patched[ENTRY + offset] = {engine: slots for engine, slots in bundle.items() if slots}
        commit(bundle_effect(patched[ENTRY + offset], scratch, memory, allow_flow=True), scratch, memory)
    if any((memory[word].origin, memory[word].mask) != (word, 0) for word in restored):
        raise ValueError("abstract partial restore failed")
    release = {}
    for start in RESTORE_STARTS:
        words = set(range(start, start + 8))
        reads = [tick for tick, event in enumerate(events) if words & event.reads]
        writes_before = [tick for tick, event in enumerate(events) if words & event.stores]
        release[start] = max(max(reads, default=0), max(writes_before, default=-1) + 1)
    roots = {str(word): writers[reg] for word, reg in source.items()}
    roots["mask"] = writers[MASK_REGISTER]
    roots.update(pointer_roots)
    return RestorePlan(
        patched,
        roots,
        restored,
        {
            "extra_cycles_with_late_relocation": 3,
            "incremental_restore": {"alu": len(decode), "load": len(literal), "store": len(writes)},
            "target_starts": list(RESTORE_STARTS),
            "all_input_restore_release": release,
            "scratch_payload_start": data,
            "source_registers": source,
            "pointer_registers": pointers,
            "pointer_literals": literal,
        },
    )
