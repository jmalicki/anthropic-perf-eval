"""Word-level proofs for temporary-memory rewrites on the single-core VLIW machine.

Model a leased region during its lifetime. Its previous and final contents may be
discarded by the caller. Other memory starts arbitrary and must be preserved. The
compiler must separately establish that no original observer needs a leased word
during this interval and that all required live-outs are subsequently produced.

Address intervals use mathematical word indices with a 32-bit representability
bound, so an in-bounds lane index also denotes the machine's unsigned address.
TM-affine covers the address arithmetic of the optional boolean-bit lowering.
"""

from functools import partial

import z3

from problem import VLEN
from .rewrites import _refute


def _memory():
    return z3.Array("initial_memory", z3.IntSort(), z3.BitVecSort(32))


def _fits(base, width, size):
    return z3.And(0 <= base, base + width <= size, size <= 2**32)


def _inside(word, base, width):
    return z3.And(base <= word, word < base + width)


def _write_words(memory, base, words):
    for lane, value in enumerate(words):
        memory = z3.Store(memory, base + lane, value)
    return memory


def _round_trip(width, *, clobber=False):
    """A scalar or contiguous vector store, followed by a later load of all lanes."""
    base, size, probe = z3.Ints("base size probe")
    initial = _memory()
    values = [z3.BitVec(f"value{i}", 32) for i in range(width)]
    after = _write_words(initial, base, values)
    if clobber:
        # A scalar store can invalidate one lane of an otherwise matching vstore.
        after = z3.Store(after, base + width - 1, z3.BitVec("clobber", 32))

    violations = [z3.Select(after, base + i) != value for i, value in enumerate(values)]
    violations.append(z3.And(z3.Not(_inside(probe, base, width)), after[probe] != initial[probe]))
    return _refute("temporary store/reload", z3.And(_fits(base, width, size), z3.Or(violations)))


def _evacuate_and_restore(width):
    """Check the before, temporary, and restored versions of one disjoint block."""
    base, size, probe = z3.Ints("base size probe")
    initial = _memory()
    original = [initial[base + lane] for lane in range(width)]
    metadata = [z3.BitVec(f"metadata{lane}", 32) for lane in range(width)]
    staged = _write_words(initial, base, metadata)
    restored = _write_words(staged, base, original)
    violations = [staged[base + lane] != word for lane, word in enumerate(metadata)]
    violations.append(restored[probe] != initial[probe])
    return _refute("evacuate and restore", z3.And(_fits(base, width, size), z3.Or(violations)))


def _bank_select(width, *, sink_alias=False, collide=False, premature_read=False):
    """Pre-fill false lanes, conditionally route true lanes, then read the bank.

    The sink may contain a single shared dead word or several dead words. Stores
    are committed in lane order in this model. A client may retain that ordering.
    """
    base, sink, sink_size, size, probe = z3.Ints("bank sink sink_size size probe")
    initial = _memory()
    guards = [_fits(base, width, size), _fits(sink, sink_size, size), sink_size > 0]
    if not sink_alias:
        guards.append(z3.Or(sink + sink_size <= base, base + width <= sink))

    bits = [z3.Bool(f"take_true{i}") for i in range(width)]
    if collide:
        guards.extend([bits[0], bits[-1]])
    yes = [z3.BitVec(f"true{i}", 32) for i in range(width)]
    no = [z3.BitVec(f"false{i}", 32) for i in range(width)]
    filled = _write_words(initial, base, no)
    committed = filled
    for i in range(width):
        dead = z3.Int(f"dead{i}")
        guards.append(_inside(dead, sink, sink_size))
        # The mutation directs the last true lane onto the first live bank lane.
        target = base if collide and i == width - 1 else base + i
        committed = z3.Store(committed, z3.If(bits[i], target, dead), yes[i])

    # Reads in the bundle of the routing stores still observe the pre-bundle image.
    visible = filled if premature_read else committed
    wrong_lane = [visible[base + i] != z3.If(bits[i], yes[i], no[i]) for i in range(width)]
    frame_violation = z3.And(
        z3.Not(_inside(probe, base, width)), z3.Not(_inside(probe, sink, sink_size)), committed[probe] != initial[probe]
    )
    return _refute("temporary bank select", z3.And(*guards, z3.Or(*wrong_lane, frame_violation)))


def _affine_address(*, require_bit):
    """A 0/1 bit can choose a word address by multiply-add modulo 2**32."""
    bit, target, sink = z3.BitVecs("bit target sink", 32)
    address = sink + bit * (target - sink)
    if require_bit:
        violation = z3.And(z3.Or(bit == 0, bit == 1), address != z3.If(bit != 0, target, sink))
    else:
        violation = z3.And(address != target, address != sink)
    return _refute("affine bank address", violation)


def _vector_bounds(*, only_first_word=False):
    base, size, lane = z3.Ints("bank size lane")
    required = 1 if only_first_word else VLEN
    return _refute(
        "full vector bounds",
        z3.And(
            _fits(base, required, size),
            0 <= lane,
            lane < VLEN,
            z3.Not(_inside(base + lane, 0, size)),
        ),
    )


TEMPORARY_MEMORY_CHECKS = [
    ("TM-scalar", "Scalar store/reload and frame", partial(_round_trip, 1)),
    ("TM-vector", "Contiguous vector store/reload and frame", partial(_round_trip, VLEN)),
    ("TM-restore", "A saved vector restores arbitrary original words and frame", partial(_evacuate_and_restore, VLEN)),
    (
        "TM-clobber",
        "An intervening scalar store can invalidate a vector reload",
        partial(_round_trip, VLEN, clobber=True),
    ),
    ("TM-bank", "Conditional stores implement lane-wise select and preserve the frame", partial(_bank_select, VLEN)),
    ("TM-sink-alias", "An overlapping sink can corrupt a live bank lane", partial(_bank_select, VLEN, sink_alias=True)),
    (
        "TM-collision",
        "Two active lanes cannot generally route to one bank word",
        partial(_bank_select, VLEN, collide=True),
    ),
    (
        "TM-same-bundle",
        "A reload in the routing bundle can read a stale bank",
        partial(_bank_select, VLEN, premature_read=True),
    ),
    (
        "TM-affine",
        "Boolean multiply-add selects the correct 32-bit address",
        partial(_affine_address, require_bit=True),
    ),
    (
        "TM-nonboolean",
        "An unrestricted multiplier can route outside both choices",
        partial(_affine_address, require_bit=False),
    ),
    ("TM-bounds", "Every lane of an in-bounds vector access is addressable", _vector_bounds),
    (
        "TM-short-lease",
        "Checking only the first word can leave a vector lane outside memory",
        partial(_vector_bounds, only_first_word=True),
    ),
]

EXPECT_SAT = {"TM-clobber", "TM-sink-alias", "TM-collision", "TM-same-bundle", "TM-nonboolean", "TM-short-lease"}
