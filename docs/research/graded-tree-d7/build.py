"""Form the complete Tree-minus-one D7 layout for the Values-only grader."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / d) for d in ("tree-d7-compose", "tree-d7-lease")]
from geometry import s, z
from pure_replay import replay
from releases_alias import original_roles
from versions import BindingConflict, VersionProgram
from scripts.research.frozen_region import FrozenRegion
from verification.scratch_lane_demand import load_demand

base = s.base
G = base.graph


def id_of(code, dates, ref, op=None):
    t, e, i = ref
    slot = G.slots[ref] if op is None else op
    date = dates[t]
    found = [j for j, row in enumerate(code[date].get(e, ())) if row == slot]
    assert len(found) == 1, (ref, date, slot, found, code[date])
    return date, e, found[0]


def operand(op, field):
    [out] = [x for x in op.operands if x.field == field]
    return out


def rewrite_tables(migrate):
    # Planning input is the original runnable #779, with its real SRAM image.
    # The two staged layouts would collide if replayed before moving D7.
    source, dates = z.compose(s.executable, 3, 57)
    intermediate, new_dates, price = migrate.rewrite(source, dates)
    return source, dates, intermediate, new_dates, price


def substitute_clock(source, dates, code, new_dates):
    # #790 inserts only ALU/optional FLOW helpers around original bundles.
    # Its clock mapping is known on every pre-existing base tick. Locate
    # introduced setup bundles without assuming a uniform prefix shift.
    remap = {}
    for t, date in sorted(dates.items(), key=lambda item: item[1]):
        remap[date] = new_dates[t]
    for t in range(len(source)):
        if t in remap:
            continue
        left = max((p for p in remap if p < t), default=None)
        if left is None:
            remap[t] = t
        else:
            remap[t] = remap[left] + (t - left)
    assert len(set(remap.values())) == len(source)
    for src, dest in remap.items():
        assert dest < len(code)
        if src not in dates.values():
            assert source[src] == code[dest], (src, dest)
    return remap


def audit_raw(source, old_dates, exclude, d7, banks):
    masks = load_demand(source)
    latest = defaultdict(int)
    banks_at = defaultdict(list)
    for ref in sorted(banks):
        banks_at[old_dates[ref[0]]].append(ref)
    bank_addresses = {}
    for header in (7, 8):
        bank_state = {}

        def record(t, regs, memory):
            for j, op in enumerate(source[t].get("load", ())):
                ref = (t, "load", j)
                if op[0] == "const" or ref in exclude or ref in d7:
                    continue
                assert op[0] in ("load", "vload")
                width = 8 if op[0] == "vload" else 1
                mask = masks[t, op[1]]
                for p in regs[op[2]].values:
                    for lane in range(width):
                        i = p + lane
                        rel = i - header
                        if 0 <= rel < 511 and mask & (1 << lane):
                            latest[rel] = max(latest[rel], t)
            for ref in banks_at[t]:
                q = G.slots[ref]
                ptr = q[1] if ref[1] == "store" else q[2]
                value = regs[ptr].const
                assert value is not None
                bank_state[ref] = value - header

        base.prove(source, header, observe=record)
        if bank_addresses:
            assert bank_addresses == bank_state
        bank_addresses = bank_state
    return latest, bank_addresses


def pay_copies(vm, copies):
    """Allocate any overflow in new ALU bundles immediately before capture."""
    by_tick = defaultdict(list)
    occupied = Counter()
    pending = set(copies)
    for key, inst in vm.instructions.items():
        if key in pending:
            by_tick[inst.tick].append(inst)
        elif inst.engine == "alu":
            occupied[inst.tick] += 1
    added = 0
    for tick, ops in sorted(by_tick.items()):
        excess = ops[max(0, 12 - occupied[tick]) :]
        blocks = (len(excess) + 11) // 12
        if not blocks:
            continue
        cutoff = tick + added
        for inst in vm.instructions.values():
            if inst.tick >= cutoff:
                inst.tick += blocks
        for i, inst in enumerate(excess):
            inst.tick = cutoff + i // 12
        added += blocks
    return added


def construct(migrate, bank_alu=False, keep_versions=False, direct_bank=None, scalar_raw=False):
    D3, D5, BANK_LOADS, BANK_STORES, BANK_RESTORES = original_roles()
    stock, dates, code, shifted_dates, price = rewrite_tables(migrate)
    date = substitute_clock(stock, dates, code, shifted_dates)
    vm = VersionProgram(code, 1536)
    # Limit memory stores that used the old bank: the D7 stage must own the
    # full geometric band. The original secondary restore obligations are
    # absent from this physical Values-only contract.
    aliases = {r: id_of(stock, dates, r) for r in BANK_LOADS | BANK_STORES}
    d7 = {r for _, loads, _ in base.source_sites(base.tape).values() for r in loads}
    old_d7 = {id_of(stock, dates, r) for r in d7}
    relocated = {id_of(stock, dates, r) for r in D3 | D5 | BANK_LOADS}
    raw_through, bank_addresses = audit_raw(stock, dates, relocated, old_d7, BANK_LOADS | BANK_STORES)
    assert set(bank_addresses) == BANK_LOADS | BANK_STORES
    offsets = sorted(set(bank_addresses[r] for r in BANK_LOADS))
    print("bank bases", offsets, "last other raw demand", max(raw_through.values()), flush=True)
    bank_map = {offset + i: 56 + 8 * k + i for k, offset in enumerate(offsets) for i in range(8)}
    assert len(offsets) <= 8 and all(bank_addresses[r] in bank_map for r in BANK_STORES)

    first_header = vm.instructions[date[0], "load", 1]
    tree = first_header.word(1, 4)
    slab = first_header.word(1, 5)
    # Same two mixed-width operands checked by the executable #787 header
    # control. Their ignored coordinates must not tie the cached Tree value
    # to later unrelated XOR destinations.
    for t, lanes in ((44, (2, 3, 7)), (67, (7,))):
        [inst] = [
            inst
            for k, inst in vm.instructions.items()
            if k[0] == date[t] and k[1] == "store" and inst.slot[0] == "vstore" and inst.slot[2] == 514
        ]
        p = operand(inst, 2)
        assert all(p.words[i] in operand(first_header, 1).words for i in lanes)
        p.words = tuple(None if i in lanes else v for i, v in enumerate(p.words))
    prefix = []
    before = defaultdict(list)

    def add(t, engine, slot, writes, reads):
        ref = vm.add(t, engine, slot, writes, reads)
        return vm.instructions[ref]

    def helper(t, engine, slot, writes, reads):
        inst = add(t, engine, slot, writes, reads)
        before[t].append(inst)
        return inst

    bank_words = {}
    for old, new in bank_map.items():
        v = vm.new_word(0)
        bank_words[old] = v
        if not bank_alu:
            prefix.append([add(2, "flow", ["add_imm", 0, 0, new], [(v,)], [(slab,)])])
    for ref in BANK_LOADS | BANK_STORES:
        t, e, i = aliases[ref]
        real = vm.instructions[date[t], e, i]
        f = 1 if e == "store" else 2
        operand(real, f).words = (bank_words[bank_addresses[ref]],)

    def rewire_banks(mode):
        original_order = list(vm.instructions)
        dependencies, _, _ = base.merge_profiles(s.profiles)
        bank_users = defaultdict(list)
        for node in vm.instructions.values():
            for use in node.operands:
                if not use.write:
                    for lane, value in enumerate(use.words):
                        bank_users[value].append((use, lane))
        candidates = {}
        for ref in sorted(BANK_LOADS):
            t, e, i = aliases[ref]
            read_ref = (date[t], e, i)
            read = vm.instructions[read_ref]
            assert read.slot[0] == "vload"
            retired = {read_ref: read}
            rewires = []
            captures = []
            for lane, value in enumerate(operand(read, 1).words):
                [(writer, field)] = dependencies[ref, lane]
                assert field == 0 and writer in BANK_STORES
                w, j, k = aliases[writer]
                key = date[w], j, k
                inst = vm.instructions[key]
                assert inst.slot[0] == "store"
                retired[key] = inst
                captured = inst.word(2)
                edits = [(node, i, value, captured) for node, i in bank_users[value]]
                rewires.extend(edits)
                captures.append((inst.tick, value, captured, edits))
            assert len(retired) == 9
            candidates[ref] = retired, rewires, captures
        assert sum(len(ops) for ops, _, _ in candidates.values()) == len(
            {key for ops, _, _ in candidates.values() for key in ops}
        )
        masks = load_demand(base.tape)
        other_stores = {
            w
            for (read, lane), uses in dependencies.items()
            if read not in BANK_LOADS and masks[read[0], base.graph.write[read][0]] & (1 << lane)
            for w, _ in uses
        }
        assert other_stores.isdisjoint(BANK_STORES)

        def toggle(ref, remove):
            ops, edits, _ = candidates[ref]
            if remove:
                for key in ops:
                    del vm.instructions[key]
            else:
                vm.instructions.update(ops)
            for use, lane, old, new in edits:
                assert use.words[lane] == (old if remove else new)
                replacement = new if remove else old
                use.words = (*use.words[:lane], replacement, *use.words[lane + 1 :])

        def change(edits):
            for use, lane, old, new in edits:
                assert use.words[lane] == old
                use.words = (*use.words[:lane], new, *use.words[lane + 1 :])

        accepted = []
        copies = []
        if mode == "all":
            accepted = list(candidates)
            for ref in accepted:
                toggle(ref, True)
        elif mode == "partial":
            individual = []
            for ref in candidates:
                toggle(ref, True)
                try:
                    if not vm.resolve(1536, collect=True):
                        individual.append(ref)
                finally:
                    toggle(ref, False)
            for ref in individual:
                toggle(ref, True)
                if vm.resolve(1536, collect=True):
                    toggle(ref, False)
                else:
                    accepted.append(ref)
            print("independent zero-copy bank loads", len(individual), individual, flush=True)
        elif mode == "repair":
            accepted = list(candidates)
            for removed, _, captures in candidates.values():
                for key in removed:
                    del vm.instructions[key]
                for t, value, captured, edits in captures:
                    key = vm.add(t, "alu", ["+", 0, 0, 0], [(value,)], [(captured,), (first_header.word(2),)])
                    copies.append((key, vm.instructions[key], edits))
            assert not vm.resolve(1536, collect=True), "fully copied banks must preserve relative bindings"
            for index, (key, operation, edits) in enumerate(copies):
                del vm.instructions[key]
                change(edits)
                if vm.resolve(1536, collect=True):
                    change((use, lane, new, old) for use, lane, old, new in edits)
                    vm.instructions[key] = operation
                if index % 64 == 63:
                    print("tested copied bank lanes", index + 1, flush=True)
        fresh = [key for key, _, _ in copies if key in vm.instructions]
        vm.instructions = {key: vm.instructions[key] for key in [*original_order, *fresh] if key in vm.instructions}
        added_ticks = pay_copies(vm, fresh)
        print("direct bank loads", len(accepted), "copied lanes", len(fresh), "extra bundles", added_ticks, flush=True)
        return {aliases[ref] for ref in accepted}, added_ticks

    # Retain only old native protected restores with another live reason.
    for ref in BANK_RESTORES:
        t, e, i = id_of(stock, dates, ref)
        real = (date[t], e, i)
        # #790 may already have removed it.
        candidates = [
            k for k, inst in vm.instructions.items() if k[0] == real[0] and k[1] == e and inst.slot == stock[t][e][i]
        ]
        if candidates:
            [k] = candidates
            del vm.instructions[k]

    # The old absolute slab root and three detached constant address results
    # become Tree-relative P00 values, also used by the body D7 VSTOREs.
    literal_clocks = {}
    producer_date = s.producers[0][0]
    for offset, ref in s.producers.items():
        if not offset:
            candidates = [
                (t, "load", j)
                for t in range(dates[producer_date], dates[producer_date] + 10)
                for j, q in enumerate(stock[t].get("load", ()))
                if q == ["const", G.write[ref][0], s.anchor]
            ]
        else:
            candidates = [
                (t, "load", j)
                for t in range(dates[ref[0]], dates[ref[0]] + 3)
                for j, q in enumerate(stock[t].get("load", ()))
                if q == ["const", G.write[ref][0], s.anchor + offset]
            ]
        if not candidates:
            continue
        [old] = candidates
        t, e, j = old
        p = vm.instructions.pop((date[t], e, j))
        v = p.word(1)
        inst = None if bank_alu else helper(date[t], "flow", ["add_imm", 0, 0, offset - 1], [(v,)], [(tree,)])
        literal_clocks[offset] = (date[t], v, inst)
    assert len(literal_clocks) == 4 and 0 in literal_clocks

    stock_graph = FrozenRegion(stock, (), start=0, stop=len(stock))

    def live_scratch(original, word):
        ref = stock_graph.source(word, original)
        if ref is None:
            return word
        t, e, j = ref
        inst = vm.instructions[date[t], e, j]
        [node] = [o for o in inst.operands if o.write]
        return node.words[word - stock[t][e][j][1]]

    if bank_alu:
        one = live_scratch(2, 9)
        two = live_scratch(2, 57)
        four = live_scratch(2, 471)
        sixteen = first_header.word(1, 0)
        batch = first_header.word(1, 2)

        def scalar(operator, a, b, out=None):
            out = vm.new_word(0) if out is None else out
            return out, add(2, "alu", [operator, 0, 0, 0], [(out,)], [(a,), (b,)])

        def group(*values):
            prefix.append([inst for _, inst in values])

        a = scalar("+", one, two)  # 3
        b = scalar("+", four, one)  # 5
        c = scalar("+", four, two)  # 6
        d = scalar("+", four, four)  # 8
        e = scalar("*", sixteen, four)  # 64
        f = scalar("+", batch, batch)  # 512
        g = scalar("-", tree, one, literal_clocks[0][1])
        group(a, b, c, d, e, f, g)
        seven = scalar("+", a[0], four)
        low = scalar("-", e[0], d[0])
        high = scalar("+", e[0], d[0])
        top = scalar("+", g[0], f[0])
        twenty_four = scalar("+", sixteen, d[0])
        group(seven, low, high, top, twenty_four)
        order = sorted(bank_map, key=bank_map.get)
        assert [bank_map[w] for w in order] == list(range(56, 80))
        bases = tuple(scalar("+", slab, k, bank_words[order[8 * i]]) for i, k in enumerate((low[0], e[0], high[0])))
        assert set(literal_clocks) == {0, 488, 496, 504}
        extras = tuple(
            scalar("-", top[0], k, literal_clocks[512 - v][1])
            for v, k in ((24, twenty_four[0]), (16, sixteen), (8, d[0]))
        )
        group(*bases, *extras)
        bits = (one, two, a[0], four, b[0], c[0], seven[0])
        values = [
            scalar("+", base[0], v, bank_words[order[8 * i + j + 1]])
            for i, base in enumerate(bases)
            for j, v in enumerate(bits)
        ]
        group(*values[:12])
        group(*values[12:])

    # With the original demanded VLOAD lanes 5..7, the native anchor
    # P00 is also the stage address. Stage packet zero shifts its physical
    # write right by one (to Tree), preserving the preceding header word.
    stage = []
    for offset, ref in sorted(s.stages.items()):
        old_t = dates[ref[0]]
        payload_src = G.slots[ref][2] + (offset == 0)
        [index] = [
            i for i, op in enumerate(stock[old_t].get("store", ())) if op[0] == "vstore" and op[2] == payload_src
        ]
        node = vm.instructions[date[old_t], "store", index]
        if offset == 0:
            operand(node, 1).words = (tree,)
        p = operand(node, 2)
        dead = (3, 7) if not offset else (0, 4)
        p.words = tuple(None if lane in dead else v for lane, v in enumerate(p.words))
        stage.append((offset, node))

    # Original R9 pointer is unchanged by shifting P7 down 2,048 relative to
    # the original dual-ABI coordinate. Static leaf biases absorb the change.
    existing_dates = tuple(dates[producer_date] + i for i in range(1, 5))
    leaves = {}
    for t in existing_dates:
        node = vm.instructions.pop((date[t], "flow", 0))
        leaves[node.slot[1]] = node.word(1)
    round_batch = first_header.word(1, 2)
    one = live_scratch(existing_dates[0], 9)
    two = live_scratch(existing_dates[0], 57)
    if scalar_raw:
        assert bank_alu, "the scalar form uses four early address-offset constants"
        bias_ops = [
            (t, "+", leaves[out], f[0], bits[k])
            for t, out, k in zip(existing_dates, (719, 433, 698, 432), (6, 5, 4, 3), strict=True)
        ]
        r9 = {ref for _, _, ref in base.source_sites(base.tape).values()}
        r10 = {u for r in r9 for u in G.uses[r] if G.slots[u][0] == "multiply_add"}
        r9_loads = {u for r in r9 for u in G.uses[r] if u[1] == "load"}
        r10_loads = {u for r in r10 for u in G.uses[r]}
        assert len(r9_loads) == len(r10_loads) == 256
        assert all(G.uses[r] <= r9_loads | r10 for r in r9)
        selectors = {G.source(G.slots[r][4], r[0]) for r in r10}
        choices = {G.source(w, r[0]) for r in selectors for w in G.slots[r][3:]}
        [root] = [r for r in choices if G.slots[r][0] == "vbroadcast"]
        [lower] = choices - {root}
        padding = G.uses[root] - selectors - {lower}
        assert len(padding) == 3 and padding <= set(s.stages.values())
        assert all(G.slots[r][2] == G.write[root][-1] for r in padding)
        bias_ref = G.source(G.slots[root][2], root[0])
        assert G.uses[bias_ref] == {root} and G.slots[bias_ref][0] == "-"
        t, e, i = id_of(stock, dates, bias_ref)
        operand(vm.instructions[date[t], e, i], 2).words = (two,)
        masks = load_demand(base.tape)
        for ref in r9_loads | r10_loads:
            assert G.slots[ref][0] == "vload" and masks[ref[0], G.write[ref][0]] == 128
            t, e, i = id_of(stock, dates, ref)
            inst = vm.instructions[date[t], e, i]
            dest = operand(inst, 1)
            dest.words = (dest.words[7],)
            inst.slot = ["load", inst.slot[1] + 7, inst.slot[2]]
    else:
        bias_ops = zip(
            existing_dates,
            ("+", "-", "-", "-"),
            (leaves[719], leaves[433], leaves[698], leaves[432]),
            (round_batch, leaves[719], leaves[719], leaves[433]),
            (round_batch, one, two, two),
            strict=True,
        )
    for t, name, out, a, b in bias_ops:
        add(date[t], "alu", [name, 0, 0, 0], [(out,)], [(a,), (b,)])

    first_d7 = min(date[old[0]] for old in old_d7)
    held = max(date[t] for t in raw_through.values())
    assert held < first_d7, (held, first_d7)
    assert all(date[dates[ref[0]]] < first_d7 for ref in s.stages.values())
    added_alu = defaultdict(list)
    delayed = defaultdict(list)
    zero = first_header.word(2)
    deferred = []
    for offset, node in stage:
        old_tick = node.tick
        start_word = offset - 1 if offset else 0
        raw_end = date[max(raw_through.get(w, 0) for w in range(start_word, start_word + 8))]
        if raw_end > old_tick:
            if not keep_versions:
                p = operand(node, 2)
                copied = []
                for lane, v in enumerate(p.words):
                    if v is None:
                        copied.append(None)
                        continue
                    new = vm.new_word(lane)
                    added_alu[old_tick].append(add(old_tick, "alu", ["+", 0, 0, 0], [(new,)], [(v,), (zero,)]))
                    copied.append(new)
                p.words = tuple(copied)
            delayed[raw_end].append(node)
            deferred.append((offset, old_tick, raw_end))
    print("deferred packets", deferred, flush=True)
    fixed = {id(inst) for group in prefix for inst in group}
    fixed.update(id(n) for group in before.values() for n in group)
    fixed.update(id(n) for group in added_alu.values() for n in group)
    fixed.update(id(n) for group in delayed.values() for n in group)
    start = {}
    off = 0
    for t in range(len(code) + 1):
        if t == 2:
            for group in prefix:
                for inst in group:
                    inst.tick = t + off
                off += 1
        for inst in before[t]:
            inst.tick = t + off
            off += 1
        alus = added_alu[t]
        for i in range(0, len(alus), 12):
            for inst in alus[i : i + 12]:
                inst.tick = t + off
            off += 1
        start[t] = t + off
        stores = delayed[t]
        for i in range(0, len(stores), 2):
            off += 1
            for inst in stores[i : i + 2]:
                inst.tick = t + off
    for node in vm.instructions.values():
        if id(node) not in fixed:
            node.tick = start[node.tick]
    vm.mask_dead_reads()
    taken_banks, extra_ticks = rewire_banks(direct_bank) if direct_bank else (set(), 0)
    physical = {}
    counters = Counter()
    for ref, inst in vm.instructions.items():
        key = (inst.tick, inst.engine)
        physical[ref] = (*key, counters[key])
        counters[key] += 1
    original_loads = {
        (t, "load", i): physical[date[t], "load", i]
        for t, bundle in enumerate(stock)
        for i, slot in enumerate(bundle.get("load", ()))
        if slot[0] != "const" and (t, "load", i) not in taken_banks
    }
    roles = {
        id_of(stock, dates, r): tag
        for tag, seq in (("d3", D3), ("d5", D5), ("d7", d7), ("bank", BANK_LOADS))
        for r in seq
    }
    bank_roles = {aliases[r]: (bank_addresses[r], bank_map[bank_addresses[r]]) for r in BANK_LOADS}
    return vm, start[len(code)] + extra_ticks, price, (stock, original_loads, roles, bank_roles)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("migrate_dir", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--verify", action="store_true")
    p.add_argument("--bank-alu", action="store_true")
    p.add_argument("--direct-bank", choices=("all", "partial", "repair"), help="test R7 bank forwarding")
    p.add_argument("--no-deferred-copies", action="store_true")
    p.add_argument("--scalar-raw", action="store_true", help="scalarize all 512 R9/R10 raw gathers")
    args = p.parse_args()
    sys.path.insert(0, str(args.migrate_dir))
    import migrate

    vm, h, price, models = construct(migrate, args.bank_alu, args.no_deferred_copies, args.direct_bank, args.scalar_raw)
    print("height", h, "pressure", vm.pressure(), "prices", price, flush=True)
    try:
        layout = vm.resolve(1536)
    except BindingConflict as err:
        print("binding chain", [(*row, vm.instructions[row[3]].slot) for row in err.chain], flush=True)
        for v in err.words:
            print(
                "conflict version",
                v,
                vm.origins[v],
                [
                    (ref, inst.tick, inst.slot, op.field, op.write)
                    for ref, inst in vm.instructions.items()
                    for op in inst.operands
                    if v in op.words
                ],
                flush=True,
            )
        raise
    tape, checked = vm.lower(layout, h)
    counts = Counter(e for b in tape for e, ops in b.items() for _ in ops)
    print("reaching reads", checked, "counts", counts, flush=True)
    replay(tape)
    if args.verify:
        from verify_layout import verify

        before, refs, kinds, bank_offsets = models
        verify(before, tape, refs, kinds, bank_offsets)
    if args.out:
        with args.out.open("x") as f:
            json.dump(tape, f, separators=(",", ":"))


if __name__ == "__main__":
    main()
