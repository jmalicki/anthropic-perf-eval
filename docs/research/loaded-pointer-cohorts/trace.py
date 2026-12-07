"""Trace native and reference pointer fields through load and store versions."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import gzip
from hashlib import sha256
from pathlib import Path
import json
import random

from semantic_floor import lift, live_jobs

from scripts import lane_role_attribution as attribution
from scripts.research.scratch_order_cut import decode
from upstream.tests import frozen_problem as fp

REFERENCE = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
DUAL16 = "8ba50f954b5e9a384568285de24574fad4601a3256cc09bc87e82b3fabd2aac4"
ORDINARY = "de116cef306a72aa112c8896b41ece23407c1846ac5f9c71686603310707bc03"


def wire(value):
    return json.dumps(value, separators=(",", ":")).encode()


def read(path, expected):
    raw = path.read_bytes()
    value = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    program = value["instrs"] if isinstance(value, dict) else value
    if sha256(wire(program)).hexdigest() != expected:
        raise ValueError(f"unexpected ordered input: {path}")
    return program


@dataclass(frozen=True)
class Access:
    opcode: str
    base: int
    words: tuple[int, ...]


class Trace(attribution.TraceMachine):
    def __init__(self, mem, program, region, matches):
        super().__init__(mem, program, region, matches)
        self.path = []
        self.flow_ops = Counter()
        self.indirect_jump_ticks = []
        self.access = {}

    def step(self, instr, core):
        tick = self.cycle
        if tick != len(self.path):
            raise ValueError("expected one committed bundle per counted cycle")
        self.flow_ops.update(s[0] for s in instr.get("flow", ()))
        if any(s[0] == "jump_indirect" for s in instr.get("flow", ())):
            self.indirect_jump_ticks.append(tick)
        self.path.append({e: [sl for sl in ops if sl[0] not in ("jump", "jump_indirect")] for e, ops in instr.items()})
        for engine in ("load", "store"):
            for i, slot in enumerate(instr.get(engine, ())):
                op = slot[0]
                if op == "const":
                    continue
                width = fp.VLEN if op in ("vload", "vstore") else 1
                address = slot[1] if engine == "store" else slot[2] + (slot[3] if op == "load_offset" else 0)
                base = core.scratch[address]
                words = tuple(
                    core.scratch[slot[2] : slot[2] + width] if engine == "store" else self.mem[base : base + width]
                )
                if len(words) != width:
                    raise ValueError(f"out-of-range access at {tick}/{engine}/{i}")
                self.access[tick, engine, i] = Access(op, base, words)
        super().step(instr, core)


def logical_indices(tree, inputs):
    rows = []
    idx, retained = inputs.indices[:], inputs.values[:]
    for _ in range(inputs.rounds):
        rows.append(idx[:])
        retained = [fp.myhash(v ^ tree.values[i]) for i, v in zip(idx, retained, strict=True)]
        idx = [
            (j if j < len(tree.values) else 0)
            for i, v in zip(idx, retained, strict=True)
            for j in (2 * i + 1 + (v & 1),)
        ]
    return rows


def run(program, seed):
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    h = logical_indices(tree, inputs)
    entry = fp.build_mem_image(tree, inputs)
    matches, output = attribution.signatures(tree, inputs)
    attribution.extra_signatures(tree, inputs, matches)
    forest, indices, values = entry[4:7]

    def region(addr):
        return (
            "header"
            if addr < forest
            else "tree"
            if addr < indices
            else "indices"
            if addr < values
            else ("values" if addr < values + 256 else "extra")
        )

    trace = Trace(entry, program, region, matches)
    trace.run()
    if trace.mem[values : values + 256] != output:
        raise ValueError("frozen Values mismatch")
    roles, _ = attribution.classify(trace, region, values)
    written = {
        word for (t, e, i), a in trace.access.items() if e == "store" for word in range(a.base, a.base + len(a.words))
    }
    frame = {
        "protected_words_written": sum(addr < indices for addr in written),
        "protected_words_changed": sum(a != b for a, b in zip(trace.mem[:indices], entry[:indices], strict=True)),
        "extra_words_changed": sum(
            a != b for a, b in zip(trace.mem[values + 256 :], entry[values + 256 :], strict=True)
        ),
    }
    return trace, region, roles, h, entry, frame


def event(g, n):
    info = g.info[n]
    if g.kind[n] == "store":
        return info[-1][0], "store", info[3]
    return info[-1][0], info[1], info[2]


def lane(g, n):
    return g.info[n][4 if g.kind[n] == "store" else 3]


def item_for(trace, node, round_):
    matches = {
        item
        for label, r, item in trace.sigs.get(node, ())
        if r == round_ and attribution.anchor_category(label) == "node xor"
    }
    if len(matches) != 1:
        raise ValueError("gather payload has no unique reference item")
    return next(iter(matches))


def view(graph, trace, node):
    t, e, i = event(graph, node)
    a = trace.access[t, e, i]
    l = lane(graph, node)
    return {"tick": t, "slot": i, "op": a.opcode, "lane": l, "base": a.base, "value": a.words[l]}


def cohort(trace, roles, logical):
    g = trace.g
    by_event, uses = defaultdict(list), defaultdict(list)
    for n, sources in enumerate(g.preds):
        for p, edge in sources:
            uses[p].append((n, edge))
        if g.kind[n] in ("load", "store"):
            by_event[event(g, n)].append(n)
    headers, table = [], []
    target_tokens, bank_tokens, write_tokens, far_tokens = set(), set(), set(), set()
    for slot, nodes in by_event.items():
        a = trace.access[slot]
        if a.opcode != "vload":
            continue
        src = g.preds[nodes[0]][0][0]
        if g.kind[src] != "load":
            continue
        _, (bank, _) = g.preds[src]
        if g.kind[bank] != "store":
            headers.append(
                {"region": g.info[bank][-1], "word": g.info[bank][1], "consumer": list(slot), "payload_base": a.base}
            )
            continue
        producer = g.preds[bank][1][0]
        if g.kind[producer] != "load":
            raise ValueError("feedback bank pointer did not come from a load")
        far = g.preds[producer][1][0]
        if g.kind[far] != "store":
            raise ValueError("pointer table comes from unowned memory")
        anchors = [
            (n, c)
            for n in nodes
            for c, edge in uses[n]
            if edge == attribution.DATA and roles.get(c, ())[:2] == ("node xor", 7)
        ]
        ((live, consumer),) = anchors
        item = item_for(trace, consumer, 7)
        entry = {
            "item": item,
            "heap_d5": logical[5][item],
            "heap_d7": logical[7][item],
            "node": view(g, trace, live),
            "reload": view(g, trace, src),
            "bank_store": view(g, trace, bank),
            "record_load": view(g, trace, producer),
            "record_store": view(g, trace, far),
        }
        if not (
            entry["reload"]["value"]
            == entry["bank_store"]["value"]
            == entry["record_load"]["value"]
            == entry["record_store"]["value"]
            == a.base
        ):
            raise ValueError("pointer changed along the exact memory chain")
        target_tokens.update(nodes)
        bank_tokens.add(src)
        write_tokens.add(bank)
        far_tokens.add(far)
        table.append(entry)
    return headers, table, uses, by_event, (target_tokens, bank_tokens, write_tokens, far_tokens)


def span(values):
    values = list(values)
    return [min(values), max(values)] if values else []


def operation(g, node):
    kind = g.kind[node]
    return f"{kind}:{g.info[node][4]}" if kind in ("alu", "valu", "flow", "load") else kind


def ancestors(g, roots, roles):
    seen, pending = set(), list(roots)
    anchors = {"hash", "node xor", "parity"}
    while pending:
        node = pending.pop()
        if node in seen or g.kind[node] not in ("alu", "valu", "flow"):
            continue
        if node not in roots and roles.get(node, (None,))[0] in anchors:
            continue
        seen.add(node)
        pending.extend(p for p, _ in g.preds[node])
    return seen


def price(g, roots, roles):
    cone = ancestors(g, roots, roles)
    return {
        "direct_distinct_lanes": dict(Counter(operation(g, n) for n in roots)),
        "cone_slots": dict(Counter(k[1] for k in {event(g, n) for n in cone})),
        "cone_lanes": dict(Counter(operation(g, n) for n in cone)),
    }


def r7_address_cost(trace, roles, by_event, uses):
    g = trace.g
    gathers = []
    for slot, nodes in by_event.items():
        if trace.access[slot].opcode == "vload":
            matches = [
                c
                for node in nodes
                for c, edge in uses[node]
                if edge == attribution.DATA and roles.get(c, ())[:2] == ("node xor", 7)
            ]
            if matches:
                (consumer,) = matches
                gathers.append((item_for(trace, consumer, 7), nodes[0]))
    if {item for item, _ in gathers} != set(range(256)) or len(gathers) != 256:
        raise ValueError("could not find one R7 gather per item")
    roots = {g.preds[node][0][0] for _, node in gathers}
    cone = ancestors(g, roots, roles)
    return {
        "gathers": len(gathers),
        "direct": dict(Counter(operation(g, n) for n in roots)),
        "r7_cone": dict(Counter(operation(g, n) for n in cone if roles.get(n, (None, None))[1] == 7)),
    }


def transparent_memory(g, initial):
    seen = set(initial)
    work = list(seen)
    for node in work:
        kind = g.kind[node]
        if kind not in ("load", "store") and not (kind == "flow" and g.info[node][4] in ("select", "vselect")):
            continue
        for pred, edge in g.preds[node]:
            if edge == attribution.DATA and pred not in seen:
                seen.add(pred)
                work.append(pred)
    return seen


def leases(trace, by_event, uses, holders):
    g = trace.g
    versions = defaultdict(list)
    for (_, engine, _), nodes in by_event.items():
        if engine == "store":
            for node in nodes:
                versions[g.info[node][1]].append(node)
    lifetime = []
    unread = 0
    for node in holders:
        write = event(g, node)[0]
        reads = [
            event(g, consumer)[0]
            for consumer, edge in uses[node]
            if g.kind[consumer] == "load" and edge == attribution.DATA
        ]
        last = max(reads) if reads else None
        unread += not reads
        next_write = next(
            (event(g, successor)[0] for successor in versions[g.info[node][1]] if event(g, successor)[0] > write), None
        )
        if last is not None and next_write is not None and next_write < last:
            raise ValueError("reaching memory version crosses a later write")
        lifetime.append((write, last, next_write))
    return {
        "versions": len(lifetime),
        "writes": span(a for a, _, _ in lifetime),
        "unread_versions": unread,
        "last_reads": span(b for _, b, _ in lifetime if b is not None),
        "next_writes": span(c for _, _, c in lifetime if c is not None),
        "maximum_live_ticks": max(b - a for a, b, _ in lifetime if b is not None),
        "same_bundle_read_overwrite": sum(b is not None and b == c for _, b, c in lifetime),
        "never_overwritten": sum(c is None for _, _, c in lifetime),
    }


def paid_scatter(trace, uses, by_event, table, d6_writes, pointer_writers, roles, region):
    g = trace.g
    fields = defaultdict(set)
    q_fields = (5, 3, 6, 4)
    for row in table:
        load = row["record_load"]
        loaded = by_event[load["tick"], "load", load["slot"]]
        for q, field in enumerate(q_fields):
            writers = [n for n, edge in uses[loaded[field]] if edge == attribution.DATA and g.kind[n] == "store"]
            if not writers:
                raise ValueError("a packet field has no static store payload reader")
            for node in writers:
                fields[event(g, node)].add((row["item"], q))
    d6 = {event(g, n) for n in d6_writes}
    if not pointer_writers <= fields.keys():
        raise ValueError("a surviving pointer lacks a direct candidate packet writer")
    if any(
        region(a.base + lane) not in ("indices", "values")
        for slot in fields
        for a in [trace.access[slot]]
        for lane in range(len(a.words))
    ):
        raise ValueError("candidate writes extend beyond the disposable-input/output slab")

    def issued(slots):
        return dict(Counter(trace.access[slot].opcode for slot in slots))

    roots = {g.preds[by_event[s][0]][0][0] for s in fields}
    cone = ancestors(g, roots, roles)
    boundary = {p for n in cone for p, _ in g.preds[n] if p not in cone}
    predicates = Counter(f"{roles[n][0]}@{roles[n][1]}" for n in boundary if n in roles)
    return {
        "r7_candidate_writers": issued(fields),
        "r6_reaching_and_r7_candidate": issued(d6 & fields.keys()),
        "r6_and_r7_reaching": issued(d6 & pointer_writers),
        "r7_candidate_reaching_neither_reload": issued(fields.keys() - d6 - pointer_writers),
        "union": issued(d6 | fields.keys()),
        "fields_per_candidate": dict(Counter(f"{trace.access[s].opcode}:{len(z)}" for s, z in fields.items())),
        "items_per_candidate": dict(
            Counter(f"{trace.access[s].opcode}:{len({i for i, _ in z})}" for s, z in fields.items())
        ),
        "candidate_addr_cost": price(g, roots, roles),
        "candidate_addr_boundary_predicates": dict(predicates),
    }


def cross_seed_choice(first, second):
    counters = Counter()
    for item, a in first.items():
        b = second[item]
        if a[0] == b[0]:
            continue
        lane = "odd" if item % 2 else "even"
        counters[f"{lane}_q_changed"] += 1
        if a[1] == b[1]:
            counters[f"{lane}_same_writer"] += 1
            if abs(a[2] - b[2]) == 1 and abs(a[3] - b[3]) == 1:
                counters[f"{lane}_same_writer_shifted_destination"] += 1
    return dict(counters)


def writer_id(trace, row, by_event):
    rec, writer = row["record_load"], row["bank_store"]
    node = by_event[writer["tick"], "store", writer["slot"]][writer["lane"]]
    load = by_event[rec["tick"], "load", rec["slot"]][rec["lane"]]
    pc, load_pc = trace.g.info[node][2], trace.g.info[load][0]
    stored_reg = trace.program[pc]["store"][writer["slot"]][2] + writer["lane"]
    loaded_reg = trace.program[load_pc]["load"][rec["slot"]][1] + rec["lane"]
    if stored_reg != loaded_reg:
        raise ValueError("a reaching writer's payload is not the same physical scratch word")
    q = row["heap_d7"] - 4 * row["heap_d5"] - 3
    return q, (pc, writer["slot"]), writer["base"], writer["lane"]


def reference_detail(trace, table, roles, uses, by_event, identities, entry, region):
    g = trace.g
    final_load, bank_load, near, far = identities
    tree, indices = entry[4:6]
    row_slots = {}
    q_fields = (5, 3, 6, 4)
    for row in table:
        r5, r7 = row["heap_d5"], row["heap_d7"]
        q = r7 - 4 * r5 - 3
        store, gather = row["record_store"], row["node"]
        slot = store["tick"], "store", store["slot"]
        if row_slots.setdefault(r5, slot) != slot or not 0 <= q < 4 or store["lane"] != q_fields[q]:
            raise ValueError("inconsistent D5 packet-to-descendant correspondence")
        expected_writer = "store" if row["item"] % 2 else "vstore"
        if row["bank_store"]["op"] != expected_writer or gather["lane"] != 2 or gather["base"] != 514 - 4 * (r7 - 127):
            raise ValueError("unexpected bank ownership or R7 coordinate")
    if set(row_slots) != set(range(31, 63)) or len(set(row_slots.values())) != 32:
        raise ValueError("incomplete record construction")
    payloads = set()
    all_far = set()
    for r5, slot in row_slots.items():
        access = trace.access[slot]
        if access.opcode != "vstore" or any(region(access.base + i) not in ("indices", "values") for i in range(8)):
            raise ValueError("D5 packet is outside its disposable backing")
        for q, field in enumerate(q_fields):
            if access.words[field] != 514 - 4 * (4 * r5 + 3 + q - 127):
                raise ValueError("D5 pointer formula failed on a constructed field")
            node = by_event[slot][field]
            all_far.add(node)
            payloads.add(g.preds[node][1][0])
        for field, heap in enumerate((2 * r5 + 1, 2 * r5 + 2, r5)):
            node = by_event[slot][field]
            root = g.preds[node][1][0]
            atoms = [
                g.info[g.preds[p][1][0]]
                for p, _ in g.preds[root]
                if g.kind[p] == "load" and g.kind[g.preds[p][1][0]] == "init"
            ]
            if (
                operation(g, root) != "alu:^"
                or ("mem", tree + heap, "tree") not in atoms
                or access.words[field] != entry[tree + heap] ^ fp.HASH_STAGES[5][1]
            ):
                raise ValueError("D5 root or child is not the reaching entry-tree word with hash mask")
    bank_slots = {event(g, n) for n in bank_load}
    write_slots = {event(g, n) for n in near}
    dead = [n for slot in write_slots for n in by_event[slot] if n not in near]
    if any(any(edge == attribution.DATA and g.kind[c] == "load" for c, edge in uses[n]) for n in dead):
        raise ValueError("another lane of a pointer-bank store reached a load")
    live_exit = [n for n in dead if trace.mp[g.info[n][1]] == n]
    if any(region(g.info[n][1]) != "indices" for n in live_exit):
        raise ValueError("an unrelated pointer-bank store lane reaches protected/output memory")
    d6_roots = [
        p
        for n, role in roles.items()
        if role[:2] == ("node xor", 6)
        for p, edge in g.preds[n]
        if edge == attribution.DATA
    ]
    d6_chain = transparent_memory(g, d6_roots)
    d6_writes = {
        n
        for n in d6_chain
        if g.kind[n] == "store" and region(g.info[n][1]) == "indices" and g.kind[g.preds[n][1][0]] == "load"
    }
    d6_loads = {n for n in d6_chain if g.kind[n] == "load" and g.preds[n][1][0] in d6_writes}
    d6_reload_slots = {event(g, n) for n in d6_loads}
    d7_setup = {g.preds[n][1][0] for n in final_load if lane(g, n) == 2}
    if any(g.kind[n] != "store" or region(g.info[n][1]) != "tree" for n in d7_setup):
        raise ValueError("R7 root load no longer comes from a protected Tree version")
    for row in table:
        if row["node"]["value"] != entry[tree + row["heap_d7"]] ^ fp.HASH_STAGES[5][1]:
            raise ValueError("R7 root does not match the logical masked node")
    return {
        "d5_record_vstores": len(row_slots),
        "d5_record_vloads": len({(r["record_load"]["tick"], r["record_load"]["slot"]) for r in table}),
        "d5_record_word0_span": span(trace.access[s].base - indices for s in row_slots.values()),
        "d5_record_regions": dict(Counter(region(trace.access[s].base) for s in row_slots.values())),
        "d5_pointer_fields_distinct_read": len(far),
        "d5_pointer_payload_cost": price(g, payloads, roles),
        "d5_pointer_field_lifetimes": leases(trace, by_event, uses, all_far),
        "bank_reaching_writers": dict(Counter(trace.access[s].opcode for s in write_slots)),
        "paid_scatter": paid_scatter(trace, uses, by_event, table, d6_writes, write_slots, roles, region),
        "bank_unread_store_lanes": len(dead),
        "bank_unread_store_lanes_remaining_in_indices": len(live_exit),
        "bank_reload_vloads": len(bank_slots),
        "bank_reload_bases_relative_to_indices": sorted({trace.access[s].base - indices for s in bank_slots}),
        "bank_store_address_cost": price(g, {g.preds[n][0][0] for n in near}, roles),
        "bank_reload_address_cost": price(g, {g.preds[n][0][0] for n in bank_load}, roles),
        "bank_pointer_lifetimes": leases(trace, by_event, uses, near),
        "d6_reload_vloads": len(d6_reload_slots),
        "d6_reload_bases_relative_to_indices": sorted({trace.access[s].base - indices for s in d6_reload_slots}),
        "d6_bank_writers": dict(Counter(trace.access[s].opcode for s in {event(g, n) for n in d6_writes})),
        "d6_read_and_d7_write_same_word_bundle": len(
            {(event(g, n)[0], g.info[g.preds[n][1][0]][1]) for n in d6_loads}
            & {(event(g, n)[0], g.info[n][1]) for n in near}
        ),
        "r7_root_reaching_setup_vstores": len({event(g, n) for n in d7_setup}),
        "r7_gather_ranges": span(r["node"]["tick"] for r in table),
        "first_indirect_jump": min(trace.indirect_jump_ticks, default=None),
    }


def normalized(trace, roles):
    physical_fmas = []
    terms, stores, addresses = lift(trace.path, vector_fmas=physical_fmas)
    jobs = {
        n
        for n, head, tail, kind in live_jobs(terms, stores, frozenset())
        if kind == "arithmetic" and head >= 3 and tail >= 1 and terms.nodes[n][0] == "multiply_add"
    }
    physical = [
        op for op in decode(trace.path, split_binary=False) if op.engine == "valu" and op.slot[0] == "multiply_add"
    ]
    graph = trace.g
    locations = {
        (graph.info[n][-1][0], graph.info[n][2], graph.info[n][3]): roles[n]
        for n in trace.arith
        if graph.info[n][4] == "multiply_add"
    }
    by_tick = defaultdict(list)
    for k, bundle in enumerate(trace.path):
        by_tick[k] = [i for i, slot in enumerate(bundle.get("valu", ())) if slot[0] == "multiply_add"]
    positions = Counter()
    kinds = defaultdict(set)
    for op, nodes in zip(physical, physical_fmas, strict=True):
        j = positions[op.cycle]
        positions[op.cycle] += 1
        si = by_tick[op.cycle][j]
        for l, node in enumerate(nodes):
            if node in jobs:
                role = locations.get((op.cycle, si, l))
                if role is None:
                    raise ValueError("cannot bind physical FMA to normalized term")
                kinds[node].add(tuple(role[:2]))
    if set(kinds) != jobs:
        raise ValueError("some mandatory FMA terms have no physical occurrence")
    classification = Counter()
    for candidates in kinds.values():
        if len(candidates) != 1:
            classification["shared"] += 1
        else:
            role, r = next(iter(candidates))
            classification[f"{role}@{r}"] += 1
    return {
        "mandatory_fma": len(jobs),
        "labels": dict(classification),
        "load_address_operators": {f"{op}:{kind}": count for (op, kind), count in addresses.items()},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for label in ("reference", "dual16", "ordinary"):
        ap.add_argument(label, type=Path)
    ap.add_argument("--profiles", action="store_true")
    args = ap.parse_args()
    report = {}
    for label, sha in (("reference", REFERENCE), ("dual16", DUAL16), ("ordinary", ORDINARY)):
        program = read(getattr(args, label), sha)
        cases = []
        writers = []
        for seed in (123, 9241):
            trace, region, roles, logical, entry, frame = run(program, seed)
            headers, table, uses, by_event, identities = cohort(trace, roles, logical)
            rec = {
                "seed": seed,
                "cycles": trace.cycle,
                "frame": frame,
                "header_loaded_addresses": headers,
                "table_loaded_addresses": len(table),
                "issued_slots": trace.issued,
                "flow_ops": dict(trace.flow_ops),
                "r7": r7_address_cost(trace, roles, by_event, uses),
            }
            if label == "reference":
                rec["records"] = reference_detail(trace, table, roles, uses, by_event, identities, entry, region)
                writers.append({r["item"]: writer_id(trace, r, by_event) for r in table})
            if args.profiles:
                rec["normalized"] = normalized(trace, roles)
            cases.append(rec)
        report[label] = {"instruction_sha256": sha, "cases": cases}
        if writers:
            report[label]["cross_seed_choice"] = cross_seed_choice(*writers)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
