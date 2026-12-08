"""Compose canonical bankless D3/D5 scratch coordinates on the graded producer."""

from collections import Counter, defaultdict
from itertools import product
import argparse
import json
from pathlib import Path
import sys

import build
from stage_packing import pack_stage_windows
from versions import BindingConflict
from pure_replay import replay

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("migrate_dir", type=Path)
p.add_argument("--out", type=Path, required=True)
p.add_argument("--audit", type=Path)
p.add_argument("--full-bias-groups", type=int, default=0)
p.add_argument("--strip-unused", action="store_true")
p.add_argument("--packed-stage", action="store_true")
parents = p.add_mutually_exclusive_group()
parents.add_argument("--split-d14", action="store_true")
parents.add_argument("--signed-parent", action="store_true")
parents.add_argument("--tagged-parent", action="store_true")
p.add_argument("--paired-stage", action="store_true")
p.add_argument("--paired-parent-stage", action="store_true")
args = p.parse_args()
if args.split_d14 and not args.packed_stage:
    p.error("--split-d14 requires --packed-stage")
if args.paired_stage and not args.tagged_parent:
    p.error("paired records require the tagged layout")
if args.paired_parent_stage and not args.paired_stage:
    p.error("--paired-parent-stage requires --paired-stage")
sys.path.insert(0, str(args.migrate_dir))
import migrate

vm, height, _, model = build.construct(migrate, bank_alu=True, keep_versions=True, scalar_raw=True)
stock = model[0]
_, remap_from, roles, _ = model


def positions():
    seen = Counter()
    mapped = {}
    for key, inst in vm.instructions.items():
        tick, engine = inst.tick, inst.engine
        mapped[key] = (tick, engine, seen[tick, engine])
        seen[tick, engine] += 1
    return mapped


backref = {dst: ref for ref, dst in positions().items()}
src, dates, shifted, shifted_dates, _ = build.rewrite_tables(migrate)
assert stock == src
rd = build.substitute_clock(stock, dates, shifted, shifted_dates)
G = build.G
base = build.base
d3, d5, banks, bank_stores, _ = build.original_roles()


def key(ref):
    t, e, i = build.id_of(stock, dates, ref)
    return rd[t], e, i


def node(ref):
    return vm.instructions[key(ref)]


def field(ref, i):
    return build.operand(node(ref), i).words


def set_word(inst, field, words):
    build.operand(inst, field).words = tuple(words)


def set_opcode(inst, engine, name):
    inst.engine = engine
    inst.slot[0] = name


prefix = []
extra = defaultdict(list)
before_extra = defaultdict(list)
new_stores = defaultdict(list)


def add(engine, slot, writes, reads):
    i = vm.add(0, engine, slot, writes, reads)
    return vm.instructions[i]


def single(engine, tag, ops):
    out = vm.new_word(0)
    inst = add(
        engine,
        [tag, 0, *(([0] * len(ops)) if tag != "const" else list(ops))],
        [(out,)],
        [(o,) for o in ops] if tag != "const" else [],
    )
    return out, inst


def const(v):
    out, op = single("load", "const", [v & 0xFFFFFFFF])
    prefix.append(op)
    return out


def alu(name, a, b):
    out, op = single("alu", name, [a, b])
    prefix.append(op)
    return out


def splat(x):
    out = tuple(vm.new_word(i) for i in range(8))
    op = add("valu", ["vbroadcast", 0, 0], [out], [(x,)])
    prefix.append(op)
    return out


header = vm.instructions[0, "load", 1]
tree = header.word(1, 4)
indices = header.word(1, 5)
zero = header.word(2)
# Each issue is recorded. Early literals in this control come from the normal LOAD port.
C = {n: const(n) for n in (-4087, -128, -64, -32, -21, -16, -8, -5, 1, 2, 4, 8, 45, 173)}
q_true = splat(alu("+", indices, C[45]))
q_false = splat(alu("+", indices, C[173]))
minus64, minus32, minus16, minus8, scale = (splat(C[n]) for n in (-64, -32, -16, -8, 2))
d5_yes, d5_no = (splat(C[n]) for n in (-21, -5))
c0 = alu("+", tree, const(-8709)) if args.tagged_parent else alu("-", C[-4087], tree)
bias0 = splat(c0)
bias1 = splat(alu("+", c0, C[-8]))
if args.full_bias_groups:
    assert 0 < args.full_bias_groups <= 32
    cm4 = const(-4)
    c2 = alu("+", c0, cm4)
    bias2 = splat(c2)
    bias3 = splat(alu("+", c2, C[-8]))

signed = None
if args.signed_parent or args.tagged_parent:
    from signed_parent import selected, tagged_layouts, tagged_child

    signed = next(tagged_layouts()) if args.tagged_parent else selected()
    print("signed parent", signed, "starts", [signed.row(r) for r in range(8)], flush=True)

    def literal(n):
        if n not in C:
            C[n] = const(n)
        return C[n]

    q_true = splat(alu("+", indices, literal(signed.bias)))
    q_false = splat(alu("+", indices, literal(signed.bias + 128)))
    parent_steps = [minus8 if step == -8 else splat(literal(step)) for step in signed.steps]
    # Clear five low bits to recover the canonical 32-word D5 block.
    # Indices = Tree + 2047, so the two ABI-dependent adjustments
    # from a 2048-based page to Q3 are Tree+7 and Tree-9.
    d5_no = splat(alu("+", tree, literal(7)))
    d5_yes = splat(alu("+", tree, literal(-9)))
stage_base = indices
if args.tagged_parent:
    stage_base = literal(2048)
    q_true = splat(literal(2048 + signed.bias))
    q_false = splat(literal(2048 + signed.bias + 64))
    parent_steps = [splat(literal(step)) for step in signed.steps]
    from solver.count_bounds.cursor_mask import cursor_masks

    [mask_fit] = cursor_masks((2048 + signed.row(r), [2048 + tagged_child(r, 0, b) for b in (0, 1)]) for r in range(8))
    mask_b4_true = splat(literal(mask_fit.masks[1]))
    mask_b4_false = splat(literal(mask_fit.masks[0]))
    ones = splat(C[1])
    scale = splat(C[4])
# Ordinary D3 and D14 both use this exact signed path shape.
roots3 = {G.source(G.slots[r][2], r[0]) for r in d3}
roots5 = {G.source(G.slots[r][2], r[0]) for r in d5}
assert len(roots3) == 64 and len(roots5) == 32
# R3 and D14 groups can interleave. Match the R3 sites by their D5 users.
early = {G.version(r, G.slots[r][4]) for r in roots5}
assert len(early) == 32 and early <= roots3
late = roots3 - early if args.split_d14 else set()
late_bias_nodes = []
if late:
    old_stride_true = splat(C[8])
op_changed = []
for ptr in sorted(roots3):
    _, _, n2, old_stride, old_bias = G.slots[ptr]
    branch1 = G.version(ptr, old_stride)
    branch0 = G.version(ptr, old_bias)
    assert G.slots[branch1][0] == G.slots[branch0][0] == "vselect"
    assert G.uses[branch0] == {ptr} and G.uses[branch1] == {ptr}
    b0 = node(branch0)
    if ptr in late:
        late_bias_nodes.append(b0)
        b1 = node(branch1)
        set_word(b1, 3, old_stride_true)
        set_word(b1, 4, minus8)
        continue
    # D3 loads from Q3+5, Q3=I+8+32*(7−4b0−2b1−b2), n2=b2−2.
    set_word(b0, 3, q_true)
    set_word(b0, 4, q_false)
    b1 = node(branch1)
    if signed:
        set_word(b1, 3, parent_steps[1])
        set_word(b1, 4, parent_steps[0])
    else:
        set_opcode(b1, "valu", "multiply_add")
        set_word(b1, 3, minus64)
        set_word(b1, 4, field(branch0, 1))
        op_changed.append(b1)
        f = node(ptr)
        set_word(f, 3, minus32)
        set_word(f, 4, field(branch1, 1))
if args.tagged_parent:
    checks = defaultdict(list)
    for ptr in roots5:
        for lane in range(8):
            addr = G.slots[ptr][2] + lane
            src = G.source(addr, ptr[0])
            t, e, i = build.id_of(stock, dates, src)
            slot = stock[t][e][i]
            checks[t].append(slot[3] + addr - slot[1])

    def verify_digit(t, scratch, memory):
        assert all(scratch[word].const == 2**32 - 2 for word in checks.get(t, ()))

    for header_size in (7, 8):
        base.prove(stock, header_size, observe=verify_digit)
for ptr in sorted(roots5):
    _, _, n4, stride, ancestor = G.slots[ptr]
    choose = G.version(ptr, stride)
    p3 = G.version(ptr, ancestor)
    assert p3 in roots3 and G.slots[choose][0] == "vselect" and G.uses[choose] == {ptr}
    if args.tagged_parent:
        digits = {G.source(n4 + i, ptr[0]) for i in range(8)}
        for source in digits:
            inst = node(source)
            assert G.slots[source][0] == "|" and G.uses[source] == {ptr}
            set_opcode(inst, inst.engine, "&")
            set_word(inst, 3, ones if inst.engine == "valu" else (C[1],))
        b3_words = field(choose, 2)
        del vm.instructions[key(choose)]
        mask = tuple(vm.new_word(i) for i in range(8))
        normalized = tuple(vm.new_word(i) for i in range(8))
        f = node(ptr)
        before_extra[f.tick].append(
            add("flow", ["vselect", 0, 0, 0, 0], [mask], [field(ptr, 2), mask_b4_true, mask_b4_false])
        )
        before_extra[f.tick].append(add("valu", [mask_fit.opcode, 0, 0, 0], [normalized], [field(p3, 1), mask]))
        set_word(f, 2, b3_words)
        set_word(f, 3, minus8)
        set_word(f, 4, normalized)
        continue
    op = node(choose)
    set_word(op, 3, d5_yes)
    set_word(op, 4, d5_no)
    value = tuple(vm.new_word(i) for i in range(8))
    ancestor_value = field(p3, 1)
    if signed:
        rounded = tuple(vm.new_word(i) for i in range(8))
        mask = add("valu", ["&", 0, 0, 0], [rounded], [ancestor_value, minus32])
        extra[node(p3).tick].append(mask)
        ancestor_value = rounded
    added = add("valu", ["+", 0, 0, 0], [value], [ancestor_value, field(choose, 1)])
    extra[op.tick].append(added)
    f = node(ptr)
    set_word(f, 3, minus8)
    set_word(f, 4, value)

# Every R7 consumer still provides the original exact P7 for the R9 raw observer.
memdeps, _, _ = base.merge_profiles(build.s.profiles)
seen = set()
for index, low in enumerate(sorted(base.source_sites(base.tape))):
    high = G.version(low, G.slots[low][-1])
    p00 = G.version(high, G.slots[high][-1])
    candidates = set()
    for lane in range(8):
        [(writer, field_index)] = memdeps[p00, lane]
        assert field_index == 0 and writer in bank_stores
        d5_ref = G.source(G.slots[writer][2], writer[0])
        assert d5_ref in d5
        p5 = G.source(G.slots[d5_ref][2], d5_ref[0])
        assert p5 in roots5
        assert G.slots[d5_ref][2] == G.slots[p5][1] + lane
        candidates.add(p5)
    (p5,) = candidates
    assert p5 not in seen
    seen.add(p5)
    op = node(high)
    assert op.slot[0] in ("vselect", "multiply_add")
    set_opcode(op, "flow", "vselect")
    set_word(op, 3, bias1)
    set_word(op, 4, bias0)
    op_changed.append(op)
    if index < args.full_bias_groups:
        high_other = tuple(vm.new_word(i) for i in range(8))
        alternative = add("flow", ["vselect", 0, 0, 0, 0], [high_other], [field(high, 2), bias3, bias2])
        extra[op.tick].append(alternative)
        final_bias = tuple(vm.new_word(i) for i in range(8))
        low_select = add("flow", ["vselect", 0, 0, 0, 0], [final_bias], [field(low, 2), high_other, field(high, 1)])
        before_extra[node(low).tick].append(low_select)
        set_word(node(low), 2, field(p5, 1))
        set_word(node(low), 3, scale)
        set_word(node(low), 4, final_bias)
    else:
        v = tuple(vm.new_word(i) for i in range(8))
        second = add("valu", ["multiply_add", 0, 0, 0, 0], [v], [field(p5, 1), scale, field(high, 1)])
        extra[op.tick].append(second)
        set_word(node(low), 4, v)
assert seen == roots5
for ref in banks | bank_stores:
    del vm.instructions[key(ref)]

# Build the exact layout from the original source STORE recipes.
rank = {255: 6, 260: 2, 265: 4, 270: 0, 275: 7, 280: 3, 295: 5, 300: 1}
role = {}
for old, r in rank.items():
    q = 8 + 32 * r
    for i in range(3):
        role[(signed.row(r) if signed else q + 5) + i] = old + i
    for b3, b4 in product((0, 1), repeat=2):
        n4 = b4 - 2
        previous = old + (120, -50)[b3] * n4
        p5 = q - 8 * n4 - 16 * b3
        for i in range(3):
            assert (tagged_child(r, b3, b4) if args.tagged_parent else p5) + i not in role
            role[(tagged_child(r, b3, b4) if args.tagged_parent else p5) + i] = previous + i
        assert 2 * p5 + 8 == 56 + 64 * r - 32 * b3 - 16 * b4
assert len(role) == 120
stage = {}
for h, profile in build.s.profiles:
    here = {}
    for ref in migrate.STORE:
        (addr,) = profile[ref]
        for i in range(8):
            assert (addr - h + i) not in here
            here[addr - h + i] = ref, i
    if stage:
        assert stage == here
    stage = here
lane_offsets = {0: zero, 1: C[1], 2: C[2], 5: alu("+", C[4], C[1]), 6: alu("+", C[4], C[2])}
lane_offsets[7] = alu("+", lane_offsets[6], C[1])
if signed:
    for lane in sorted({target % 8 for target in role} - lane_offsets.keys()):
        lane_offsets[lane] = literal(lane)
block_offsets = {0: zero, 1: C[8]}
for block in range(2, 1 + max(role) // 8):
    half = block // 2
    block_offsets[block] = alu("+", block_offsets[half], block_offsets[block - half])
base_addresses = {d: stage_base if d == 0 else alu("+", stage_base, v) for d, v in lane_offsets.items()}
witness = {}
for target, old in sorted(role.items()):
    ref, index = stage[old]
    writer = node(ref)
    source = writer.word(2, index)
    assert source is not None
    witness[target] = (writer.tick, source)
packed = set()
d14_blocks = (12, 11, 14, 15, 4, 3, 6, 7)
combined = {block: r for r, block in enumerate(d14_blocks)} if late else {}
for block in range(32) if args.packed_stage and not args.tagged_parent else ():
    start = block * 8
    if start + 5 in witness:
        continue
    rows = [witness[start + i] for i in range(3)]
    src = tuple(v for _, v in rows)
    if block in combined:
        r = combined[block]
        rows.extend(witness[13 + 32 * r + i] for i in range(3))
        src = tuple(v for _, v in rows)
    elif len({vm.origins[v] - i for i, v in enumerate(src)}) != 1:
        continue
    tick = max(t for t, _ in rows)
    addr = indices if not block else alu("+", indices, block_offsets[block])
    payload = (*src[:3], None, None, *src[3:]) if block in combined else (*src, None, None, None, None, None)
    store = add("store", ["vstore", 0, 0], [], [(addr,), payload])
    new_stores[tick].append(store)
    packed.add(block)
packed_words = set()
pairs = {}


def packed_stage(records):
    for tile in pack_stage_windows(records, witness):
        addr = literal(2048 + tile.offset)
        store = add("store", ["vstore", 0, 0], [], [(addr,), tile.words])
        new_stores[tile.tick].append(store)
        fields = [i for i, word in enumerate(tile.words) if word is not None]
        pairs[id(store)] = (tile.offset, tile.tick, len(fields) // 3)
        packed_words.update(tile.offset + i for i in fields)


if args.tagged_parent and args.paired_stage:
    packed_stage(tagged_child(r, b3, b4) for r, b3, b4 in product(range(8), (0, 1), (0, 1)))
    print("paired D5 windows", list(pairs.values()), "earliest D5 read", min(node(r).tick for r in d5), flush=True)
    if args.paired_parent_stage:
        packed_stage(signed.row(r) for r in range(8))
        print(
            "paired D3 windows",
            list(pairs.values())[-6:],
            "earliest D3 read",
            min(node(r).tick for r in d3),
            flush=True,
        )
elif args.tagged_parent and args.packed_stage:
    for start in range(131, 256, 8):
        # Select one contiguous triple; write the sibling after this wide store.
        # All padding and both sibling triples lie in disposable Indices.
        for offset in (0, 4):
            rows = [witness[start + offset + i] for i in range(3)]
            src = tuple(v for _, v in rows)
            if len({vm.origins[v] - i for i, v in enumerate(src)}) != 1:
                continue
            tick = max(t for t, _ in rows)
            addr = literal(2048 + start)
            group = [None] * 8
            group[offset : offset + 3] = src
            store = add("store", ["vstore", 0, 0], [], [(addr,), tuple(group)])
            new_stores[tick].append(store)
            packed_words.update(range(start + offset, start + offset + 3))
            for i in range(3):
                target = start + 4 - offset + i
                date, version = witness[target]
                witness[target] = max(date, tick + 1), version
            break
if args.packed_stage:
    print("packed staging windows", sorted(packed), "D14 packs", sorted(packed & combined.keys()), flush=True)
staged_addresses = {}
for target, (tick, source) in sorted(witness.items()):
    block, lane = divmod(target, 8)
    if block in packed or target in packed_words:
        continue
    addr = base_addresses[lane] if block == 0 else alu("+", base_addresses[lane], block_offsets[block])
    if args.tagged_parent:
        addr = literal(2048 + target)
    staged_addresses[target] = addr
    store = add("store", ["store", 0, 0], [], [(addr,), (source,)])
    new_stores[tick].append(store)
late_gathers = set()
if late:
    done = max(new_stores)
    due = min(node(ref).tick for ref in d3 if G.source(G.slots[ref][2], ref[0]) in late)
    assert done + 1 < due
    d14_blocks = (12, 11, 14, 15, 4, 3, 6, 7)
    old_true = splat(staged_addresses[109])
    old_false = splat(staged_addresses[45])
    for branch in late_bias_nodes:
        set_word(branch, 3, old_true)
        set_word(branch, 4, old_false)
    assert set(d14_blocks) <= packed
    late_gathers = {build.id_of(stock, dates, ref) for ref in d3 if G.source(G.slots[ref][2], ref[0]) in late}
    assert len(late_gathers) == 256
    print(
        "late D14 stage in Indices padding",
        len(late_gathers),
        "first consumer",
        due,
        "after canonical table stores",
        done,
        flush=True,
    )
for ref in migrate.STORE:
    del vm.instructions[key(ref)]

# Add a legal calendar for the paid stage. Move altered issues to a post-bundle
# group only when their new engine would otherwise overflow.
from problem import SLOT_LIMITS

fixed = {id(n) for n in prefix}
fixed.update(id(n) for seq in extra.values() for n in seq)
fixed.update(id(n) for seq in before_extra.values() for n in seq)
fixed.update(id(n) for seq in new_stores.values() for n in seq)
active = defaultdict(list)
for node in vm.instructions.values():
    if id(node) not in fixed:
        active[node.tick].append(node)
changed = {id(n) for n in op_changed}
clock = 0
for t in range(height):
    if t == 2:
        # Serialize the topologically ordered setup to preserve its dependencies.
        for op in prefix:
            op.tick = clock
            clock += 1
    for i in range(0, len(new_stores[t]), 2):
        for store in new_stores[t][i : i + 2]:
            store.tick = clock
        clock += 1
    for n in before_extra[t]:
        n.tick = clock
        clock += 1
    regular = active[t]
    counts = Counter(n.engine for n in regular)
    before = []
    for n in regular:
        if id(n) in changed and counts[n.engine] > SLOT_LIMITS[n.engine]:
            counts[n.engine] -= 1
            before.append(n)
    for n in before:
        n.tick = clock
        clock += 1
    for n in regular:
        if n not in before:
            n.tick = clock
    clock += 1
    for issue in extra[t]:
        issue.tick = clock
        clock += 1

vm.mask_dead_reads()
if args.strip_unused:
    retired = Counter()
    while True:
        all_uses = {
            v
            for inst in vm.instructions.values()
            for o in inst.operands
            if not o.write
            for v in o.words
            if v is not None
        }
        dead = []
        for key, inst in vm.instructions.items():
            if inst.slot[0] in ("load", "vload", "store", "vstore", "//", "cdiv", "%", "<<", ">>"):
                continue
            if all(v not in all_uses for o in inst.operands if o.write for v in o.words):
                dead.append(key)
        if not dead:
            break
        for key in dead:
            retired[vm.instructions.pop(key).engine] += 1
    print("unobserved pure issues removed", retired, flush=True)
print("pressure", vm.pressure(), "bundles", clock, flush=True)
try:
    phys, n = vm.lower(vm.resolve(1536), clock)
except BindingConflict as e:
    print(
        "Conflict",
        e.words,
        [(a, b, d, ref, f, vm.instructions[ref].slot, vm.instructions[ref].tick) for a, b, d, ref, f in e.chain],
        flush=True,
    )
    for v in e.words:
        print(
            "word",
            v,
            [
                (k, i.tick, i.slot, [(o.field, o.write, o.words.index(v)) for o in i.operands if v in o.words])
                for k, i in vm.instructions.items()
                if any(v in o.words for o in i.operands)
            ],
            flush=True,
        )
    raise
count = Counter(e for b in phys for e, ops in b.items() for _ in ops)
print("reaching reads", n, "issues", count, flush=True)
replay(phys)
with args.out.open("x") as f:
    json.dump(phys, f, separators=(",", ":"))
if args.audit:
    dests = positions()
    links = []
    for prior, old_dst in remap_from.items():
        ref = backref[old_dst]
        if ref in dests:
            links.append([prior, dests[ref], "d14" if prior in late_gathers else roles.get(prior, "raw")])
        else:
            assert roles[prior] == "bank"
    args.audit.write_text(json.dumps([stock, links], separators=(",", ":")))
