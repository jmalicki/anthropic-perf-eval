"""Compare whole straight-line physical programs by ordered symbolic memory effects."""

from dataclasses import dataclass

from solver.finite_jump_domains import Unknown, validate_slot
from upstream.tests.frozen_problem import SLOT_LIMITS
from verification.kernel_dataflow import MASK, Terms, VLEN, _execute


class PacketTerms(Terms):
    def word_address(self, base, lane):
        # The Machine indexes vector memory at the Python integer base + lane.
        # Scratch arithmetic, in contrast, wraps modulo 2**32.
        return base if lane == 0 else self._intern(("word-address", base, lane))

    def fma(self, a, b, c):
        for multiplier, source in ((a, b), (b, a)):
            value = self.const_value(multiplier)
            if value == 1:
                return self.binop("+", c, source)
            if value == MASK - 1:
                return self.binop("-", c, source)
        # Variable FMAs remain opaque, without an assumed Boolean selector.
        return self._intern(("fma", a, b, c))

    def select(self, cond, yes, no):
        left, right = self.defs[yes], self.defs[no]
        if left[0] == right[0] == "^":
            for i in (1, 2):
                for j in (1, 2):
                    if left[i] == right[j]:
                        return self.binop("^", left[i], self.select(cond, left[3 - i], right[3 - j]))
        return super().select(cond, yes, no)


@dataclass(frozen=True)
class Effect:
    state: int
    accesses: tuple


def validate_straight_line_tape(tape):
    """Check the frozen ISA before interpreting or dropping any instruction."""
    if not isinstance(tape, (list, tuple)):
        raise ValueError("expected a sequence of issue bundles")
    for cycle, bundle in enumerate(tape):
        if not isinstance(bundle, dict):
            raise ValueError(f"cycle {cycle}: expected an issue bundle")
        for engine, slots in bundle.items():
            if engine not in SLOT_LIMITS or not isinstance(slots, (list, tuple)) or len(slots) > SLOT_LIMITS[engine]:
                raise ValueError(f"cycle {cycle}: invalid issue capacity for {engine}")
            if engine == "debug":
                raise ValueError(f"cycle {cycle}: only closed straight-line regions are supported")
            for slot in slots:
                if (
                    not isinstance(slot, (list, tuple))
                    or not slot
                    or type(slot[0]) is not str
                    or any(type(arg) is not int for arg in slot[1:])
                ):
                    raise ValueError(f"cycle {cycle}: invalid {engine} instruction shape or operand type")
                try:
                    validate_slot(engine, tuple(slot))
                except Unknown as exc:
                    raise ValueError(f"cycle {cycle}: invalid instruction: {exc}") from None
                opcode = slot[0]
                if engine == "flow" and opcode not in ("vselect", "select", "add_imm"):
                    raise ValueError(f"cycle {cycle}: only closed straight-line regions are supported")
                if engine in ("alu", "valu") and opcode in ("//", "cdiv", "%"):
                    raise ValueError(f"cycle {cycle}: potentially trapping arithmetic is outside this proof")


def effects(tape, terms, size):
    validate_straight_line_tape(tape)
    state = terms._intern(("initial-memory",))
    scratch = [terms._intern(("initial-scratch", i)) for i in range(size)]
    accesses = []

    def read(addr):
        if type(addr) is not int or not 0 <= addr < size:
            raise ValueError("scratch outside target")
        return scratch[addr]

    for bundle in tape:
        pending, stores = {}, []
        for engine, slots in bundle.items():
            for slot in slots:
                name = slot[0]
                if engine == "store":
                    base = read(slot[1])
                    width = VLEN if name == "vstore" else 1
                    accesses.append((name, base))
                    for lane in range(width):
                        addr = terms.word_address(base, lane)
                        stores.append((addr, read(slot[2] + lane)))
                    continue
                if engine == "load" and name != "const":
                    offset = slot[3] if name == "load_offset" else 0
                    accesses.append((name, read(slot[2] + offset)))

                def read_word(addr):
                    return terms._intern(("read", state, addr))

                if engine == "load" and name == "vload":
                    _, dest, pointer = slot
                    base = read(pointer)
                    dests = range(dest, dest + VLEN)
                    values = [read_word(terms.word_address(base, lane)) for lane in range(VLEN)]
                else:
                    dests, values, _ = _execute(terms, read, engine, slot, read_word)
                for dst, value in zip(dests, values):
                    if dst in pending or not 0 <= dst < size:
                        raise ValueError("ambiguous or out-of-range scratch write")
                    pending[dst] = value
        for addr, val in stores:
            state = terms._intern(("write", state, addr, val))
        for addr, val in pending.items():
            scratch[addr] = val
    return Effect(state, tuple(accesses))


def compare(before, after, *, scratch_size=1536):
    """PROVED covers every initial memory/scratch for which both ISA runs are defined."""
    terms = PacketTerms()
    left = effects(before, terms, scratch_size)
    right = effects(after, terms, scratch_size)
    return "PROVED" if left == right else "UNKNOWN"
