"""Conservative scratch-word demand for straight-line schedules with memory-visible outputs."""

from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.inspect_schedule import slot_effects

BINARY = {"+", "-", "*", "//", "cdiv", "^", "&", "|", "<<", ">>", "%", "<", "=="}
FAULTING_ARITHMETIC = {"//", "cdiv", "%"}
SLOT_ARITY = {
    "alu": dict.fromkeys(BINARY, 4),
    "valu": {**dict.fromkeys(BINARY, 4), "vbroadcast": 3, "multiply_add": 5},
    "load": {"load": 3, "vload": 3, "load_offset": 4, "const": 3},
    "store": {"store": 3, "vstore": 3},
    "flow": {"add_imm": 4, "select": 5, "vselect": 5},
}


def load_demand(tape, scratch_live_out=()):
    """Return a demanded-lane mask for each (bundle, effective LOAD destination).

    Protect every STORE operand, every address calculation (including that of a
    dead LOAD), and all inputs to potentially faulting arithmetic. Predicated
    data selection propagates demand to both arms. All slots read before any
    scratch word written by the same bundle becomes visible. Unknown operations
    and ambiguous writes are rejected. Scratch data follows the unsigned word
    contract.
    """
    live = set(scratch_live_out)
    if any(type(r) is not int or not 0 <= r < SCRATCH_SIZE for r in live):
        raise ValueError("invalid scratch live-out")
    loads = {}
    for tick in reversed(range(len(tape))):
        written, inputs = set(), set()
        for engine, slots in tape[tick].items():
            if engine not in SLOT_ARITY or len(slots) > SLOT_LIMITS[engine]:
                raise ValueError(f"unsupported bundle at {tick}: {engine}")
            for slot in slots:
                if (
                    not slot
                    or not isinstance(slot[0], str)
                    or SLOT_ARITY[engine].get(slot[0]) != len(slot)
                    or any(type(value) is not int for value in slot[1:])
                ):
                    raise ValueError(f"unsupported instruction at {tick}: {slot}")
                dest, src = slot_effects(engine, list(slot))
                if any(addr < 0 or addr + width > SCRATCH_SIZE for addr, width in dest + src):
                    raise ValueError(f"scratch access out of bounds at {tick}: {slot}")
                for addr, width in dest:
                    words = set(range(addr, addr + width))
                    if written & words:
                        raise ValueError(f"ambiguous simultaneous writes at {tick}: {slot}")
                    written.update(words)
                if engine == "load":
                    [(base, width)] = dest
                    loads[tick, base] = sum(1 << lane for lane in range(width) if base + lane in live)
                if engine in ("load", "store") or slot[0] in FAULTING_ARITHMETIC:
                    for addr, width in src:
                        inputs.update(range(addr, addr + width))
                    continue
                [(base, width)] = dest
                for lane in range(width):
                    if base + lane not in live:
                        continue
                    for addr, source_width in src:
                        if source_width not in (1, width):
                            raise ValueError(f"unsupported lane map at {tick}: {slot}")
                        inputs.add(addr + (lane if source_width == width else 0))
        live.difference_update(written)
        live.update(inputs)
    return loads
