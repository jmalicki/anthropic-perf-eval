"""Check each source-version edge against unmodified ABI Machine executions."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random

import problem
from upstream.tests import frozen_problem
from scripts.kernel_lift import scratch_edges, NON_SHIFTABLE
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.frame_provenance import N, Word, bundle_effect, commit, constant
from scripts.inspect_schedule import slot_effects
from verification.scratch_lane_demand import load_demand, FAULTING_ARITHMETIC
from census import observations, lane_trace, prof, project, memory_edges, tag


def concrete(code, rows, mask, isa, seed):
    random.seed(seed)
    tree = isa.Tree.generate(10)
    data = isa.Input.generate(tree, 256, 16)
    original = isa.build_mem_image(tree, data)
    completed = list(isa.reference_kernel2(original.copy(), {}))[-1]
    vm = isa.Machine(original.copy(), code, isa.DebugInfo({}))
    vm.enable_debug = vm.enable_pause = False
    core = vm.cores[0]
    last = {}
    witnesses = defaultdict(set)
    all_reads = defaultdict(set)
    for t, bundle in enumerate(code):
        for op in rows[t]:
            if op.engine != "load" or op.slot[0] == "const":
                continue
            kind, dest, p, *extra = op.slot
            offset = extra[0] if extra else 0
            address = core.scratch[p + offset]
            for lane in range(8 if kind == "vload" else 1):
                if not mask[t, dest + offset] & (1 << lane):
                    continue
                word = address + lane
                all_reads[op.index].add((lane, word))
                if word in last:
                    source, store_lane, changed, value = last[word]
                    assert value == vm.mem[word]
                    witnesses[source, op.index].add((store_lane, lane, word, changed))
        upcoming = {}
        for op in rows[t]:
            if op.engine != "store":
                continue
            kind, p, src = op.slot
            address = core.scratch[p]
            for lane in range(8 if kind == "vstore" else 1):
                word = address + lane
                before = vm.mem[word]
                value = core.scratch[src + lane]
                upcoming[word] = op.index, lane, before != value, value
        vm.step(bundle, core)
        last.update(upcoming)
    assert vm.mem[original[6] : original[6] + 256] == completed[original[6] : original[6] + 256]
    return witnesses, all_reads


def load_window(ops, tails):
    c = Counter(tails[o.index] - 1 for o in ops if o.engine == "load")
    work = 0
    candidates = []
    for tier, n in sorted(c.items(), reverse=True):
        work += n
        candidates.append((tier + (work + 1) // 2, tier, work))
    return max(candidates)


def demanded_scratch(rows):
    live = set()
    uses = {}
    for tick, row in sorted(rows.items(), reverse=True):
        defs = set()
        inputs = set()
        for op in row:
            destinations, sources = slot_effects(op.engine, list(op.slot))
            defs.update(word for base, n in destinations for word in range(base, base + n))
            if op.engine in ("load", "store") or op.slot[0] in FAULTING_ARITHMETIC:
                words = {word for base, n in sources for word in range(base, base + n)}
            else:
                [(start, width)] = destinations
                words = {
                    base + (lane if n == width else 0)
                    for lane in range(width)
                    if start + lane in live
                    for base, n in sources
                }
            uses[op.index] = words
            inputs.update(words)
        live.difference_update(defs)
        live.update(inputs)
    last = {}
    edges = {}
    for tick, row in sorted(rows.items()):
        for op in row:
            for word in uses[op.index]:
                if word in last:
                    edges[last[word], op.index] = 1
        for op in row:
            last.update(dict.fromkeys(op.writes, op.index))
    return edges


def bank_name(word, h):
    relative = word - h
    if 0 <= relative < 511:
        return "D7-stage"
    slab = relative - 2047
    if 56 <= slab < 80:
        return "R7-transfer"
    if 240 <= slab < 288:
        return "D3-stage"
    if 0 <= slab < 392:
        return "D5-stage"
    return "other"


def staged_origins(code, rows, h):
    slab = h + 2047
    values = slab + 256
    header = [16, 2047, 256, 10, h, slab, values, values + 256][:h]
    memory = list(map(constant, header)) + [
        constant(0) if slab <= a < values else Word(origin=a) for a in range(h, values + 256)
    ]
    scratch = [constant(0)] * N
    staged = defaultdict(list)
    for tick, bundle in enumerate(code):
        for op in rows[tick]:
            if op.engine != "store":
                continue
            event = bundle_effect({"store": [op.slot]}, scratch, memory, tick=tick)
            for word in event.definite:
                val = event.memory_writes[word]
                if val.origin is not None and h + 7 <= val.origin < h + 511:
                    name = bank_name(word, h)
                    if name in ("D3-stage", "D5-stage", "D7-stage"):
                        staged[val.origin - h].append((op.index, word - h, val.mask, name))
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    return {a: sorted(v) for a, v in staged.items()}


def sparse_tail(ops, scratch, memory, *, threshold=21):
    out = defaultdict(list)
    for a, b in scratch:
        out[a].append((b, 0))
    for a, b in memory:
        if (a, b) not in scratch:
            out[a].append((b, 1))
    rows = [dict.fromkeys(range(len(ops)), None)]
    costs = dict.fromkeys(range(len(ops)), 0)
    for _ in range(threshold):
        steps = {}
        for a, successors in out.items():
            options = [(expense + costs[b], b, expense) for b, expense in successors if b in costs]
            if options:
                steps[a] = min(options)
        rows.append(steps)
        costs = {a: row[0] for a, row in steps.items()}
    kept = {}
    owners = {}
    for op in ops:
        if op.engine != "load" or op.index not in costs:
            continue
        a = op.index
        crossing = []
        for level in range(threshold, 0, -1):
            _, b, expense = rows[level][a]
            if expense:
                crossing.append((a, b))
                kept[a, b] = 1
            a = b
        owners[op.index] = crossing
    return kept, owners


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    raw = json.loads(args.tape.read_bytes())
    code = [bundle for bundle in (raw if isinstance(raw, list) else raw["instrs"]) if bundle]
    ops = checked_ops(dict(instrs=code))
    direct, rows = observations(ops)
    _, raw_s = scratch_edges(ops)
    scratch = dict.fromkeys(raw_s, 1)
    wanted_ssa = demanded_scratch(rows)
    assert set(wanted_ssa) <= set(scratch)
    eligible = {o.index for o in ops if o.engine == "valu" and o.slot[0] not in NON_SHIFTABLE}
    mask = load_demand(code)
    lanes = {h: lane_trace(code, rows, h) for h in (7, 8)}
    demand = defaultdict(dict)
    for op in ops:
        if op.engine == "load" and op.slot[0] != "const":
            lo = op.slot[1] + (op.slot[3] if op.slot[0] == "load_offset" else 0)
            for lane in range(len(lanes[7][op.index])):
                if mask[op.cycle, lo] & (1 << lane):
                    demand[op.index][lo + lane] = True
                    assert direct[op.index][lo + lane]
    vector_loads = [op for op in ops if op.slot[0] == "vload"]
    lane_counts = dict(
        vector_loads=len(vector_loads),
        lanes=8 * len(vector_loads),
        directly_read=sum(len(direct[op.index]) for op in vector_loads),
        demanded=sum(len(demand[op.index]) for op in vector_loads),
    )
    print("source", instruction_digest(code), "VLOAD lanes", lane_counts, flush=True)
    pure = prof(ops, scratch, {}, eligible)
    by_abi, sample_rows, variants = {}, {}, {}
    concrete_by_abi = {}
    target = []
    for h in (7, 8):
        trace = project(ops, lanes[h], demand)
        all_mem = memory_edges(ops, [trace], stable_store_slots=True, frontier=True)
        by_abi[h] = {e: v for e, v in all_mem.items() if tag(ops, e) == "raw"}
        sum_mem = prof(ops, scratch, all_mem, eligible)
        t = [o.index for o in ops if o.slot[0] == "vload" and pure[2][o.index] == 3 and sum_mem[2][o.index] >= 22]
        assert not target or target == t
        target = t
        print(
            "ABI",
            h,
            "demand RAW",
            len(by_abi[h]),
            "bound",
            sum_mem[3],
            "LOAD",
            load_window(ops, sum_mem[2]),
            flush=True,
        )
    for h, isa in ((7, frozen_problem), (8, problem)):
        witness = defaultdict(set)
        for seed in (1, 67, 123, 9241):
            w, seen = concrete(code, rows, mask, isa, seed)
            assert all(e in by_abi[h] for e in w), set(w) - set(by_abi[h])
            for edge, words in w.items():
                witness[edge].update(words)
            for o, pairs in seen.items():
                for lane, addr in pairs:
                    assert addr in lanes[h][o][lane]
            sample_rows[h, seed] = (len(w), sum(sum(changed for _, _, _, changed in r) for r in w.values()))
        concrete_by_abi[h] = witness
    for h in (7, 8, "union"):
        members = (7, 8) if h == "union" else (h,)
        traced_keys = set().union(*(set(concrete_by_abi[u]) for u in members))
        changed_keys = set().union(
            *({e for e, w in concrete_by_abi[u].items() if any(v[3] for v in w)} for u in members)
        )
        exact = set().union(
            *({e for e in by_abi[u] if len(lanes[u][e[0]][0]) == len(lanes[u][e[1]][0]) == 1} for u in members)
        )
        for tag_name, es in (
            ("constant-address", exact),
            ("observed", traced_keys),
            ("changed-observed", changed_keys),
        ):
            _, heads, tails, bound = prof(ops, scratch, dict.fromkeys(es, 1), eligible)
            row = dict(
                edges=len(es),
                bound=bound,
                load_bound=load_window(ops, tails),
                target_survivors=sum(tails[i] >= 22 for i in target),
                target_tails=sorted(Counter(tails[i] - 1 for i in target).items()),
            )
            print(h, tag_name, row, flush=True)
            variants[f"{h}.{tag_name}"] = row
            if tag_name == "changed-observed":
                _, heads, tails, bound = prof(ops, wanted_ssa, dict.fromkeys(es, 1), eligible)
                row = dict(
                    edges=len(es),
                    scratch_edges=len(wanted_ssa),
                    bound=bound,
                    load_bound=load_window(ops, tails),
                    target_survivors=sum(tails[i] >= 22 for i in target),
                    target_tails=sorted(Counter(tails[i] - 1 for i in target).items()),
                )
                print(h, "changed-observed-demanded-scratch", row, flush=True)
                variants[f"{h}.changed-observed-demanded-scratch"] = row
    details = []
    changed = {e for e, r in concrete_by_abi[7].items() if any(v[3] for v in r)}
    assert changed == {e for e, r in concrete_by_abi[8].items() if any(v[3] for v in r)}
    names = {e: tuple(sorted({bank_name(v[2], 7) for v in concrete_by_abi[7][e] if v[3]})) for e in changed}
    groups = Counter(names.values())
    print("changed RAW edge families", sorted(groups.items()), flush=True)
    kept, owners = sparse_tail(ops, wanted_ssa, changed)
    _, heads, tails, bound = prof(ops, wanted_ssa, kept, eligible)
    print(
        "sparse certificate",
        len(kept),
        bound,
        load_window(ops, tails),
        "families",
        Counter(names[e] for e in kept),
        flush=True,
    )
    assert len(owners) == 1711 and load_window(ops, tails) == (877, 21, 1711) and all(tails[i] >= 22 for i in target)
    origin = staged_origins(code, rows, 7)
    assert origin == staged_origins(code, rows, 8)
    assert set(origin) == set(range(7, 511))
    all_words = Counter(name for items in origin.values() for _, _, _, name in items)
    print("staged native source lane roles", all_words, "replicated", Counter(map(len, origin.values())), flush=True)
    witnessed_stage_words = {}
    origin_labels = {}
    for h, witnessed in concrete_by_abi.items():
        locations = {(a, word - h) for (a, _), cases in witnessed.items() for _, _, word, change in cases if change}
        witnessed_stage_words[h] = locations
        by_kind = Counter(name for items in origin.values() for a, word, _, name in items if (a, word) in locations)
        covered = sum(any((a, word) in locations for a, word, _, _ in items) for items in origin.values())
        origin_labels[h] = dict(kinds=dict(by_kind), covered=covered)
        print("ABI", h, "witnessed demanded source words", by_kind, "original nodes", covered, flush=True)
    for i in target:
        o = ops[i]
        lo = o.slot[1]
        entry = dict(
            op=i,
            tick=o.cycle,
            load=tuple(o.slot),
            mask=mask[o.cycle, lo],
            first_crossing=owners[i][0],
            first_crossing_family=names[owners[i][0]],
            lanes=[
                dict(
                    lane=l,
                    users=sorted(direct[i][lo + l]),
                    relative_addresses={h: sorted(a - h for a in lanes[h][i][l]) for h in (7, 8)},
                    stage_origins=[
                        dict(
                            writer=a,
                            relative_output=word,
                            xor_mask=mask,
                            table=name,
                            witnessed_abis=[h for h in (7, 8) if (a, word) in witnessed_stage_words[h]],
                        )
                        for a, word, mask, name in origin[next(iter(lanes[7][i][l])) - 7]
                    ],
                )
                for l in range(8)
            ],
        )
        details.append(entry)
    print("first target crossing families", Counter(tuple(o["first_crossing_family"]) for o in details), flush=True)
    witness_edges = [
        dict(
            edge=e,
            families=names[e],
            abis={h: sorted((p, l, word - h) for p, l, word, c in concrete_by_abi[h][e] if c) for h in (7, 8)},
        )
        for e in sorted(kept)
    ]
    receipt = dict(
        source_sha256=instruction_digest(code),
        lane_counts=lane_counts,
        variants=variants,
        samples={f"{h}.{s}": row for (h, s), row in sample_rows.items()},
        target=details,
        origin_summary=origin_labels,
        certificate=witness_edges,
    )
    with args.out.open("x") as output:
        json.dump(receipt, output, separators=(",", ":"))


if __name__ == "__main__":
    main()
