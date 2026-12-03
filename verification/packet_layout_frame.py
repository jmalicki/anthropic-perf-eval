"""Compare whole straight-line physical programs by ordered symbolic memory effects."""

from dataclasses import dataclass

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


def effects(tape, terms, size):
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
            if engine not in SLOT_LIMITS or len(slots) > SLOT_LIMITS[engine]:
                raise ValueError("invalid issue capacity")
            for slot in slots:
                if not slot or any(type(arg) is not int for arg in slot[1:]):
                    raise ValueError("expected concrete integer instruction operands")
                name = slot[0]
                if engine in ("alu", "valu") and name in ("//", "cdiv", "%"):
                    raise ValueError("potentially trapping arithmetic is outside this proof")
                if engine == "store":
                    if name not in ("store", "vstore") or len(slot) != 3:
                        raise ValueError("unknown memory effect")
                    base = read(slot[1])
                    width = VLEN if name == "vstore" else 1
                    accesses.append((name, base))
                    for lane in range(width):
                        addr = terms.word_address(base, lane)
                        stores.append((addr, read(slot[2] + lane)))
                    continue
                if engine == "flow" and name not in ("vselect", "select", "add_imm"):
                    raise ValueError("only closed straight-line regions are supported")
                if engine == "load" and name != "const":
                    offset = slot[3] if name == "load_offset" else 0
                    accesses.append((name, read(slot[2] + offset)))
                if engine not in ("alu", "valu", "flow", "load"):
                    raise ValueError("unmodeled engine")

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
