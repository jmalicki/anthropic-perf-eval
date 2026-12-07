"""Validate a zero-copy protected header and first D7 packet lease on #779."""

from collections import Counter
from geometry import z
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from scripts.research.frozen_region import FrozenRegion
from scripts.research.parent_field_liveness import read_positions
from scripts.inspect_schedule import slot_effects
from scripts.research.constant_issue_repair import checked_ops, checked_layouts
from scripts.research.affine_select_repack import issue, phased_slots
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

s = z.s
code, dates = z.compose(s.executable, 3, 57)
g = FrozenRegion(code, (), start=0, stop=len(code))
orig_first = s.stages[0][0]
stage_date = dates[orig_first]
[[_, _, shifted_data]] = [op for op in code[stage_date]["store"] if op[0] == "vstore" and op[2] == s.first_slot[2] + 1]
header = (0, "load", 1)
roots = (1, "load", 1)
later = (79, "load", 1)
assert code[0]["load"][1] == ["vload", 515, 257]
assert code[1]["load"][1] == ["vload", 307, 519]
assert code[79]["load"][1][0] == "load"
root_header = 1536
root_tree = 1544
address = 1552
zero = 1553
changes = {}


def redirect(ref, new):
    t, e, i = ref
    orig = code[t][e][i]
    old = orig[1]
    width = len(g.effects[ref][0])
    words = set(range(old, old + width))
    readers = {q for w in words for q in g.versions[w, ref]}
    for q in readers:
        k, eng, j = q
        if q == later:
            continue
        raw = code[k][eng][j]
        _, rs = slot_effects(eng, raw)
        for pos, (base, span) in zip(read_positions(eng, raw), rs, strict=True):
            matched = {w for w in range(base, base + span) if w in words and g.source(w, k) == ref}
            if matched:
                if len(matched) != span:
                    # These partially overlapping physical operands stay in place.
                    # The exact final-memory replay checks the resulting stores.
                    assert ref == header and q in {(44, "store", 0), (67, "store", 1)}, (ref, q, matched)
                    continue
                assert raw[pos] == base
                changes.setdefault(q, list(raw))[pos] = new + base - old
    if ref != later:
        changes.setdefault(ref, list(orig))[1] = new


redirect(header, root_header)
redirect(roots, root_tree)
redirect(later, root_header + 4)
new = []
for t, bundle in enumerate(code):
    if t == stage_date:
        new.extend(
            [{"flow": [["add_imm", address, root_header + 4, -5]]}, {"store": [["vstore", address, shifted_data - 1]]}]
        )
    new.append(
        {
            e: [changes.get(ref, slot) for i, slot in enumerate(ops) if (ref := (t, e, i)) != later]
            for e, ops in bundle.items()
        }
    )
new.extend([{"store": [["vstore", zero, root_header]]}, {"store": [["vstore", root_header + 4, root_tree]]}])
layout = ScratchLayout(new, zero + 1)
result = layout.lower(allocate(layout, 1536, repack_one=True))
print("scratch reads", verify_versions(new, result, zero + 1, 1536), flush=True)
meta = {"forest_height": 10, "batch_size": 256, "rounds": 16}
for h in (7, 8):
    print("frame", s.base.prove(result, h), flush=True)
for layout in checked_layouts(meta):
    terms = AliasTerms()
    mems = []
    for tape in (code, result):
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * 1536
        ops = checked_ops(meta | dict(instrs=tape))
        for _, slots in phased_slots(ops, [q.cycle for q in ops]):
            issue(terms, memory, scratch, slots)
        mems.append(memory)
    a, b = mems
    touched = a.written | b.written
    assert all(a.load(terms.const(w)) == b.load(terms.const(w)) for w in touched)
    print("symbolic", layout.forest_p, len(touched), flush=True)
print(s.samples(result, {t: q + (2 if q >= stage_date else 0) for t, q in dates.items()}, False))
print("counts", len(result), Counter(e for b in result for e, ops in b.items() for _ in ops), flush=True)
