"""Select physical instruction encodings and issue times on an imported machine suffix."""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from ortools.sat.python import cp_model

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from scripts.kernel_lift import CAP, scratch_edges
from verification.kernel_dataflow import Terms, _execute
from verification.memory_alias import AliasTerms, KOp, ValueSets


def decode(k):
    ops = []
    terms = Terms()
    zero = terms.const(0)
    for t, b in enumerate(k):
        for e, slots in b.items():
            for slot in slots:
                if e == "store":
                    writes = []
                    reads = [
                        slot[1],
                        *range(slot[2], slot[2] + (8 if slot[0] == "vstore" else 1)),
                    ]
                else:
                    writes, _, operands = _execute(terms, lambda _: zero, e, slot)
                    reads = sorted({w for lane in operands for w in lane})
                ops.append(KOp(len(ops), t, e, slot, reads, list(writes)))
    return ops


def memory_addresses(k, observe=None):
    terms = AliasTerms()
    sets = ValueSets(terms)
    fresh = 0
    regs = [terms.const(0)] * 1536
    mem = {i: terms.const(v) for i, v in enumerate([16, 2047, 256, 10, 7, 2054, 2310])}
    result = {}
    count = 0
    for t, b in enumerate(k):
        if observe:
            observe(t, terms, regs)
        pending = []
        stores = []
        for e, ss in b.items():
            for slot in ss:
                op = slot[0]
                if e == "store" or e == "load" and op != "const":
                    abs_addr = (
                        slot[1]
                        if e == "store"
                        else slot[2] + (slot[3] if op == "load_offset" else 0)
                    )
                    address = terms.const_value(regs[abs_addr])
                    width = 8 if op in ("vload", "vstore") else 1
                    result[count] = (sets.get(regs[abs_addr]), width)
                if e == "store":
                    stores.append(
                        (address, width, [regs[slot[2] + i] for i in range(width)])
                    )
                else:

                    def rd(tid):
                        addr = terms.const_value(tid)
                        if addr in mem:
                            return mem[addr]
                        nonlocal fresh
                        fresh += 1
                        return terms.mem(terms.const(2**31 + fresh))

                    w, vals, _ = _execute(terms, regs.__getitem__, e, slot, rd)
                    pending.extend(zip(w, vals))
                count += 1
        for w, v in pending:
            regs[w] = v
        for addr, width, values in stores:
            if addr is None:
                mem.clear()
            else:
                mem.update((addr + i, v) for i, v in enumerate(values))
    return result


def overlaps(a, b):
    x, n = a
    y, m = b
    return (
        x is None
        or y is None
        or any(max(i, j) < min(i + n, j + m) for i in x for j in y)
    )


def graph(ops, addresses, offset):
    edges, raw = scratch_edges(ops)
    mem = [o for o in ops if o.index + offset in addresses]
    for j, a in enumerate(mem):
        for b in mem[j + 1 :]:
            if a.engine == b.engine == "load":
                continue
            if not overlaps(addresses[a.index + offset], addresses[b.index + offset]):
                continue
            if a.cycle == b.cycle and a.engine == "store" and b.engine == "load":
                u, v = b, a
            else:
                u, v = a, b
            lag = int(u.engine == "store" and v.cycle != u.cycle)
            edges[u.index, v.index] = max(edges.get((u.index, v.index), 0), lag)
    return edges, raw


def main():
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--cut", type=int, default=855)
    p.add_argument("--rename", action="store_true")
    p.add_argument("--assoc", action="store_true")
    p.add_argument(
        "--packet",
        action="store_true",
        help="offer the matched shifted-packet form alongside the original 880",
    )
    p.add_argument("--window", type=int, default=4)
    p.add_argument("--witness", type=Path)
    p.add_argument("--write-witness", type=Path)
    a = p.parse_args()
    source = json.loads(a.source.read_text())
    incumbent = source
    if a.packet:
        from packet import transform

        source = transform(incumbent)
    k = source["instrs"]
    end = len(k) - 1
    allops = decode(k)
    ops = decode(k[a.cut :])
    for o in ops:
        o.cycle += a.cut
    if a.rename:
        rename(ops)
        for i, o in enumerate(ops):
            rebuilt = decode([{o.engine: [o.slot]}])[0]
            o.reads, o.writes = rebuilt.reads, rebuilt.writes
    addresses = memory_addresses(k)
    offset = len(allops) - len(ops)
    pairs, slots2 = alternative(ops) if a.assoc else ([], {})
    print("associations", [(ops[u].cycle, ops[v].cycle) for u, v in pairs], flush=True)
    m = cp_model.CpModel()
    gates = {}
    for u, v in pairs:
        gates[u] = gates[v] = m.new_bool_var(f"assoc{u}")
        m.add_hint(gates[u], 0)
    patterns = {}
    zero_untouched = not any(0 in o.writes for o in allops)
    ts = []
    resources = defaultdict(list)
    swaps = {}
    for o in ops:
        t = o.cycle
        i = o.index
        lo = max(a.cut, t - a.window)
        hi = min(end, t + 1)
        v = m.new_int_var(lo, hi, f"t{i}")
        ts.append(v)
        m.add_hint(v, t)
        split = o.engine == "valu" and o.slot[0] not in ("multiply_add", "vbroadcast")
        cp = (
            o.engine == "flow"
            and o.slot[0] == "select"
            and o.slot[3] == o.slot[4]
            and zero_untouched
        )
        if cp:
            patterns[i] = ["+", o.slot[1], o.slot[3], 0]
        if split or cp:
            w = m.new_bool_var(f"alu{i}")
            swaps[i] = w
            m.add_hint(w, 0)
        choices = []
        for j in range(lo, hi + 1):
            for scalar in (False, True) if split or cp else (False,):
                z = m.new_bool_var(f"op{i}_{j}_{scalar}")
                choices.append(z)
                m.add(v == j).only_enforce_if(z)
                m.add_hint(z, int(t == j and not scalar))
                if split or cp:
                    m.add(w == int(scalar)).only_enforce_if(z)
                resources[j, "alu" if scalar else o.engine].append(
                    (8 if scalar and split else 1) * z
                )
        m.add_exactly_one(choices)
    # WAW and memory are fixed; per-form scratch reads select RAW and WAR.
    import copy

    bones = copy.deepcopy(ops)
    for o in bones:
        o.reads = []
    fixed, _ = graph(bones, addresses, offset)
    for (u, v), lag in fixed.items():
        m.add(ts[v] >= ts[u] + lag)
    writers = defaultdict(list)
    for o in ops:
        for w in o.writes:
            writers[w].append(o)

    def constrain(o, slot, engine, guard):
        for w in decode([{engine: [slot]}])[0].reads:
            prev = next((p for p in reversed(writers[w]) if p.cycle < o.cycle), None)
            after = next((p for p in writers[w] if p.cycle >= o.cycle), None)
            for expression in ([ts[o.index] > ts[prev.index]] if prev else []) + (
                [ts[after.index] >= ts[o.index]]
                if after and after.index != o.index
                else []
            ):
                c = m.add(expression)
                if guard is not None:
                    c.only_enforce_if(guard)

    for o in ops:
        i = o.index
        if i in gates:
            constrain(o, o.slot, o.engine, gates[i].Not())
            constrain(o, slots2[i], o.engine, gates[i])
        elif i in patterns:
            constrain(o, o.slot, o.engine, swaps[i].Not())
            constrain(o, patterns[i], "alu", swaps[i])
        else:
            constrain(o, o.slot, o.engine, None)
    for (t, e), d in resources.items():
        m.add(sum(d) <= CAP[e])
    finish = m.new_int_var(0, end, "finish")
    m.add_max_equality(finish, ts)
    m.add_hint(finish, end)
    if a.witness:
        witness = json.loads(a.witness.read_text())
        assert witness["cut"] == a.cut and witness["window"] == a.window
        assert len(witness["deltas"]) == len(ops)
        assert set(witness["scalar"]) <= swaps.keys() and set(
            witness["reassociate"]
        ) <= {u for u, v in pairs}
        for o in ops:
            m.add(ts[o.index] == o.cycle + witness["deltas"][o.index])
        for u, v in pairs:
            m.add(gates[u] == int(u in witness["reassociate"]))
        for i, b in swaps.items():
            m.add(b == int(i in witness["scalar"]))
    if a.packet:
        choose_packet = m.new_bool_var("shifted_packet")
        result = m.new_int_var(0, end, "last_issued_tick")
        m.add(result == len(incumbent["instrs"]) - 1).only_enforce_if(
            choose_packet.Not()
        )
        m.add(result == finish).only_enforce_if(choose_packet)
        m.add_hint(choose_packet, 0)
        m.add_hint(result, len(incumbent["instrs"]) - 1)
        m.minimize(result)
    else:
        m.minimize(finish)
    s = cp_model.CpSolver()
    s.parameters.max_time_in_seconds = 25
    s.parameters.num_search_workers = 4
    status = s.solve(m)
    print(
        "status",
        s.status_name(status),
        "obj",
        s.objective_value,
        "bound",
        s.best_objective_bound,
        flush=True,
    )
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        raise RuntimeError(s.status_name(status))
    if a.packet and not s.value(choose_packet):
        a.out.write_text(json.dumps(incumbent))
        print("Retained the source schedule")
        return
    if a.write_witness:
        witness = {
            "cut": a.cut,
            "window": a.window,
            "reassociate": [u for u, v in pairs if s.value(gates[u])],
            "scalar": [i for i, b in swaps.items() if s.value(b)],
            "deltas": [s.value(ts[o.index]) - o.cycle for o in ops],
        }
        a.write_witness.write_text(json.dumps(witness, separators=(",", ":")) + "\n")
    bundles = [{} for _ in range(s.value(finish) + 1 - a.cut)]
    for o in ops:
        if o.index in gates and s.value(gates[o.index]):
            o.slot = slots2[o.index]
        target = bundles[s.value(ts[o.index]) - a.cut]
        if o.index in swaps and s.value(swaps[o.index]):
            if o.index in patterns:
                target.setdefault("alu", []).append(patterns[o.index])
                continue
            target.setdefault("alu", []).extend(
                [[o.slot[0], *(v + i for v in o.slot[1:])] for i in range(8)]
            )
        else:
            target.setdefault(o.engine, []).append(o.slot)
    source["instrs"] = k[: a.cut] + bundles
    a.out.write_text(json.dumps(source))
    print(
        "assoc",
        sum(s.value(gates[u]) for u, v in pairs),
        "moved",
        sum(s.value(ts[o.index]) != o.cycle for o in ops),
        "split",
        sum(s.value(x) for x in swaps.values()),
    )


def alternative(ops):
    import copy

    changed = copy.deepcopy(ops)
    writes = {}
    at = {}
    consumers = defaultdict(set)
    bytime = defaultdict(list)
    for o in ops:
        bytime[o.cycle].append(o)
    for bundle in bytime.values():
        for o in bundle:
            at[o.index] = dict(writes)
            for w in o.reads:
                consumers[writes.get(w, -1)].add(o.index)
        for o in bundle:
            for w in o.writes:
                writes[w] = o.index
    choices = []
    for b in reversed(ops):
        if b.engine != "valu" or b.slot[0] != "^":
            continue
        for side in (2, 3):
            t = b.slot[side]
            w = b.slot[5 - side]
            producer = at[b.index].get(t)
            if producer is None:
                continue
            a = ops[producer]
            if (
                a.engine != "valu"
                or a.slot[0] != "^"
                or a.slot[1] != t
                or consumers[producer] != {b.index}
            ):
                continue
            if not all(at[b.index].get(t + j) == producer for j in range(8)):
                continue
            inputs = list(a.slot[2:])

            def release(o, base):
                return max(
                    (
                        ops[p].cycle + 1
                        for j in range(8)
                        if (p := at[o.index].get(base + j)) is not None
                    ),
                    default=-1,
                )

            i = max(range(2), key=lambda i: release(a, inputs[i]))
            slow = inputs[i]
            if release(a, slow) <= max(release(a, inputs[1 - i]), release(b, w)):
                continue
            if any(
                at[a.index].get(base + j) != at[b.index].get(base + j)
                for base in (slow, w)
                for j in range(8)
            ):
                continue
            if any(x in {a.index, b.index} for pair in choices for x in pair):
                continue
            changed[a.index].slot = list(a.slot)
            changed[a.index].slot[2 + i] = w
            changed[b.index].slot = list(b.slot)
            changed[b.index].slot[5 - side] = slow
            choices.append((a.index, b.index))
    return choices, {i: changed[i].slot for pair in choices for i in pair}


def rename(ops):
    # Rename full-vector versions with aligned consumers, using physically
    # disjoint spare words for the suffix. No live-out scratch after return.
    last = {}
    uses = defaultdict(list)
    bytime = defaultdict(list)
    for o in ops:
        bytime[o.cycle].append(o)
    for bundle in bytime.values():
        for o in bundle:
            for w in o.reads:
                if w in last:
                    uses[last[w]].append((o, w))
        for o in bundle:
            for w in o.writes:
                last[w] = o.index
    touched = {w for o in ops for w in [*o.reads, *o.writes]}
    placement = []
    for i in range(0, 1529, 8):
        if touched.isdisjoint(range(i, i + 8)):
            placement.append(i)
    top = placement[0]
    blocks = []
    for o in ops:
        if len(o.writes) != 8:
            continue
        base = o.writes[0]
        if o.writes != list(range(base, base + 8)):
            continue
        if o.slot[1] != base:
            continue
        observed = uses[o.index]
        consumers = {r.index: r for r, _ in observed}
        valid = True
        edits = []
        for r in consumers.values():
            actual = {w for x, w in observed if x.index == r.index}
            positions = []
            for j in range(1 if r.engine == "store" else 2, len(r.slot)):
                if r.slot[0] == "add_imm" and j == 3:
                    continue
                u = r.slot[j]
                if not isinstance(u, int):
                    continue
                vector = (
                    r.engine == "valu"
                    and r.slot[0] != "vbroadcast"
                    or r.slot[0] == "vselect"
                    or (r.slot[0] == "vstore" and j == 2)
                )
                arr = set(range(u, u + (8 if vector else 1)))
                if arr & actual:
                    if not (arr <= actual):
                        valid = False
                        break
                    positions.append((j, u - base))
            if not valid:
                break
            if not positions or r.slot[0] == "load_offset":
                valid = False
                break
            edits.extend((r, j, offset) for j, offset in positions)
        if not valid:
            continue
        end = max((r.cycle for r in consumers.values()), default=o.cycle)
        free = next(
            (i for i, death in enumerate(blocks) if death < o.cycle - 6), len(blocks)
        )
        if free >= len(placement):
            continue
        if free == len(blocks):
            blocks.append(-1)
        blocks[free] = end
        addr = placement[free]
        o.slot = list(o.slot)
        o.slot[1] = addr
        for r, j, offset in edits:
            r.slot = list(r.slot)
            r.slot[j] = addr + offset
    print("registers", top, len(blocks), flush=True)


if __name__ == "__main__":
    main()
