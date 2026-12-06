"""Trace reaching versions past the R7/R9 spill to their original D5 field."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "docs/research/reference-stage-gap")]
from compare import SEEDS, program
from instruction_families import initial_prefix
from scripts import lane_role_attribution as roles


def sample(tape, seed, label):
    writes = {}
    step = roles.TraceMachine.step

    def observe(machine, instr, core):
        for slot_index, (opcode, address, data) in enumerate(instr.get("store", ())):
            for lane in range(8 if opcode == "vstore" else 1):
                writes[(machine.cycle, slot_index, lane)] = core.scratch[data + lane]
        return step(machine, instr, core)

    with patch.object(roles.TraceMachine, "step", observe):
        machine, layout, values = roles.run(tape, seed)
    classified, _ = roles.classify(machine, layout, values)
    graph = machine.g

    def parent(n, edge):
        (p,) = [p for p, e in graph.preds[n] if e == edge]
        return p

    def op(n):
        kind, info = graph.kind[n], graph.info[n]
        if kind == "store":
            return info[5]
        if kind in {"load", "alu", "valu", "flow"}:
            return info[4]
        return kind

    sets = defaultdict(set)
    counts = defaultdict(Counter)
    sites = defaultdict(set)
    for node, (role, level, opcode, *_) in classified.items():
        if (role, level, opcode) != (
            "index/address",
            9 if label == "861" else 7,
            "-" if label == "861" else "multiply_add",
        ):
            continue
        bank = graph.preds[node][-1][0]
        if op(bank) != "vload":
            continue
        spill = parent(bank, roles.DATA)
        packet = parent(spill, roles.DATA)
        setup = parent(packet, roles.DATA)
        payload = parent(setup, roles.DATA)
        base = parent(setup, roles.ADDR)
        for key, n in dict(
            bank=bank, spill=spill, packet=packet, setup=setup, payload=payload, setup_base=base
        ).items():
            counts[key][op(n)] += 1
            sets[key].add(n)
            if graph.kind[n] not in ("init", "const"):
                sites[key].add((graph.kind[n], graph.info[n][-1]))
        counts["setup_region"][machine.layout(graph.info[setup][1])] += 1
        counts["field_lane"][str(graph.info[packet][3])] += 1
    # Physical aliasing: count stage address versions that directly double as a D5 pointer payload.
    store_bases = {parent(n, roles.ADDR): [] for n, k in enumerate(graph.kind) if k == "store"}
    for n, k in enumerate(graph.kind):
        if k == "store" and graph.info[n][4] == 0:
            store_bases[parent(n, roles.ADDR)].append(n)
    intersections = Counter()
    for n in sets["payload"]:
        for s in store_bases.get(n, []):
            intersections[(op(s), machine.layout(graph.info[s][1]))] += 1
    # Enumerate every field offered by the same issued packet, irrespective of the later choice.
    packet_issues = sites["packet"]
    all_fields = set()
    carriers = set()
    for n, k in enumerate(graph.kind):
        if k != "load" or ("load", graph.info[n][-1]) not in packet_issues:
            continue
        if graph.info[n][3] not in (range(3, 7) if label == "861" else (3,)):
            continue
        stage = parent(n, roles.DATA)
        assert op(stage) == "vstore"
        carriers.add(stage)
        all_fields.add(parent(stage, roles.DATA))
    prefix = initial_prefix(seed)
    changed = {i for i, x in enumerate(prefix) if machine.mem[i] != x}
    protected = set()
    aliases = set()
    for n in all_fields:
        for store in store_bases.get(n, ()):
            if op(store) == "vstore":
                aliases.add(n)
                start = graph.info[store][1]
                protected.update(i for i in range(start, start + 8) if i < len(prefix))
    field_values = {}
    for stage in carriers:
        _, _, _, _, lane, _, issue = graph.info[stage]
        field_values[parent(stage, roles.DATA)] = writes[(*issue, lane)]
    vstore_values = {field_values[n] for n in aliases}
    offsets = Counter(min((x - b for b in vstore_values), key=lambda d: (abs(d), d < 0)) for x in field_values.values())
    address_users = {
        parent(n, roles.ADDR)
        for n, k in enumerate(graph.kind)
        if k == "load" and graph.info[n][3] == 0 and op(n) == "vload"
    }
    inventory = dict(
        bank_versions_directly_addressing_vloads=len(sets["bank"] & address_users),
        field_min=min(field_values.values()),
        field_max=max(field_values.values()),
        nearest_shared_vstore_base_delta=dict(offsets),
        offered_stage_words=len(carriers),
        distinct_offered_producers=len(all_fields),
        offered_producers_used_as_vstore_base=len(aliases),
        protected_words_written_through_alias=len(protected),
        those_words_changed_at_exit=len(protected & changed),
        total_changed_prefix=len(changed),
        offered_producer_operations=dict(Counter(map(op, all_fields))),
    )
    return dict(
        inventory=inventory,
        counts={k: dict(sorted(v.items())) for k, v in counts.items()},
        distinct_versions={k: len(v) for k, v in sets.items()},
        distinct_nonliteral_issues={k: len(v) for k, v in sites.items()},
        reused_as_store_base={str(k): v for k, v in intersections.items()},
        unique_payloads_used_as_store_base=sum(bool(store_bases.get(n)) for n in sets["payload"]),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    manifest = json.loads((ROOT / "docs/research/public-kernels/manifest.json").read_text())["kernels"]
    results = {}
    for label in ("861", "864", "865"):
        digest = manifest[label]["program_sha256"]
        tape = program(args.cache / f"{label}.kernel.json", digest)
        results[label] = dict(sha256=digest, samples={s: sample(tape, s, label) for s in SEEDS})
    print(json.dumps(results, indent=2, sort_keys=True))
