"""Temporarily stage and restore one D7 packet without adding a LOAD."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
import json
from geometry import z
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from scripts.research.constant_issue_repair import checked_ops, checked_layouts
from scripts.research.affine_select_repack import issue, phased_slots
from verification.kernel_dataflow import _WrittenMemory
from scripts.research.scalar_select_calendar import IdentityTerms

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("audit_dir", type=Path)
args = p.parse_args()
s = z.s
code, dates = z.compose(s.executable, 3, 57)
raw = json.loads((args.audit_dir / "779-7+3.json").read_text())
packet = 83
# First original exact captures are two four-word halves of neighboring raw packs.
captures = [raw["reads"][str(w)][0] for w in range(packet, packet + 8)]
t0 = raw["stage"][str(packet)]
t1 = raw["restore"][str(packet)]
tree_sources = []
stage_src = []
for h in (7, 8):

    def collect(t, scratch, memory):
        if t == t0:
            tree_sources.append(
                {(reg, w.const - h) for reg, w in enumerate(scratch) if w.const is not None and 0 <= w.const - h < 2047}
            )
            old_h = s.anchor + (packet - 3)
            (op,) = [op for op in code[t]["store"] if op[0] == "vstore" and scratch[op[1]].const == old_h]
            stage_src.append(op[2])
        for i, (tick, _, slot, _, _, dst, _) in enumerate(captures):
            if t == tick + 1:
                val = scratch[dst]
                assert val.origin == h + packet + i and val.mask == 0

    s.base.prove(code, h, observe=collect)
(legacy_src,) = set(stage_src)
tree_reg, tree_offset = min(set.intersection(*tree_sources), key=lambda q: (abs(q[1] - packet), q))
backup = 1536
address = 1544
new = []
map_ticks = {}
protected_end = -1
copies = defaultdict(list)
for lane, (t, _, _, _, _, dst, _) in enumerate(captures):
    copies[t].append(["+", backup + lane, dst, address + 1])
for t, b in enumerate(code):
    if t == t0:
        new.append({"flow": [["add_imm", address, tree_reg, packet - tree_offset]]})
        new.append({"store": [["vstore", address, legacy_src]]})
    map_ticks[t] = len(new)
    new.append(b)
    if t in copies:
        new.append({"alu": copies[t]})
    if t == t1:
        new.append({"store": [["vstore", address, backup]]})
        protected_end = len(new) - 1
layout = ScratchLayout(new, address + 2)
physical = layout.lower(allocate(layout, 1536, repack_one=True))
reads = verify_versions(new, physical, address + 2, 1536)
meta = dict(forest_height=10, batch_size=256, rounds=16)
groups = []
for sample in (code, physical):
    ops = checked_ops(dict(meta, instrs=sample))
    groups.append(phased_slots(ops, [o.cycle for o in ops]))
for layout in checked_layouts(meta):
    terms = IdentityTerms()
    mems = []
    for obs in groups:
        memory = _WrittenMemory(terms, layout.header())
        regs = [terms.const(0)] * 1536
        for _, slots in obs:
            issue(terms, memory, regs, slots)
        mems.append(memory)
    a, b = mems
    both = a.written | b.written
    bad = [
        (w, terms.defs[a.load(terms.const(w))], terms.defs[b.load(terms.const(w))])
        for w in both
        if a.load(terms.const(w)) != b.load(terms.const(w))
    ]
    assert not bad, (len(bad), bad[:16])
    print("symbolic", layout.forest_p, len(both))
for h in (7, 8):
    # Verify the whole output frame; at the restore the backup is the untouched input raw tree.
    def observe(t, scratch, memory):
        if t == protected_end:
            restore = physical[t]["store"][0]
            assert scratch[restore[1]].const == h + packet
            assert all(
                v.origin == h + packet + k and v.mask == 0 for k, v in enumerate(scratch[restore[2] : restore[2] + 8])
            )

    print(s.base.prove(physical, h, observe=observe))
print(s.samples(physical, {orig: map_ticks[t] for orig, t in dates.items()}, False))
print(Counter(e for b in physical for e, ops in b.items() for _ in ops), len(physical), reads)
