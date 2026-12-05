"""Rebuild the guarded terminal coordinate witness from its pinned native input."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import gzip
import hashlib
import heapq
from itertools import pairwise
import json
from pathlib import Path
import random

import z3

import problem
from scripts import lane_role_attribution as attribution
from scripts.research import scratch_repack
from upstream.tests import frozen_problem


ARTIFACTS = Path("docs/research/guarded-terminal-coordinate")
SEEDS = (0, 1, 2, 7, 17, 42, 123, 9241, 2026)
LAYOUTS = {7: frozen_problem, 8: problem}
PORTS = {7: (3, 0), 8: (4, 1)}


def prove_coordinates():
    """Prove the port translations in wrapping machine-word arithmetic."""
    parent, state, mask, lane, left, right = z3.BitVecs(
        "parent state mask lane left right", 32
    )

    def prove(statement):
        solver = z3.Solver()
        solver.add(z3.Not(statement))
        assert solver.check() == z3.unsat

    bit = (state ^ mask) & 1
    prove(z3.Implies((mask & 1) == 1, bit == 1 - (state & 1)))
    for header, (parent_lane, leaf_lane) in PORTS.items():
        carry = header + parent - parent_lane
        prove(2 * carry + bit + leaf_lane == header + 2 * parent + 1 + bit)
        assert 0 <= parent_lane < 8 and 0 <= leaf_lane < 8
        heap_parent = z3.And(z3.UGE(parent, 511), z3.ULE(parent, 1022))
        prove(z3.Implies(heap_parent, z3.And(
            z3.UGE(carry, header), z3.ULT(carry + 7, header + 2047)
        )))
        address = 2 * carry + bit
        terminal_width = 1 if leaf_lane == 0 else 8
        last_readable = header + 2046 + (6 if terminal_width == 8 else 0)
        prove(z3.Implies(heap_parent, z3.And(
            z3.UGE(address, header), z3.ULE(address + terminal_width - 1, last_readable)
        )))
    prove(z3.Not(z3.And(lane == 1 - 7 + 2 * left, lane == 1 - 8 + 2 * right)))


def rewrite(program, header):
    """Identify the native R9/R10 port owners and rewrite their scratch versions."""
    machine, layout, values = attribution.run(program, 123)
    roles, _ = attribution.classify(machine, layout, values)
    graph = machine.g
    users = defaultdict(list)
    for node, predecessors in enumerate(graph.preds):
        for parent, edge in predecessors:
            users[parent].append((node, edge))
    roots = [node for node, role in roles.items() if role[:2] == ("index/address", 10)]
    assert len(roots) == 256

    program = deepcopy(program)
    sites, intervals = scratch_repack._versions(program, problem.SCRATCH_SIZE)

    def site(key):
        tick, engine, index = key
        return sites[tick][engine, index]

    def slot(key):
        tick, engine, index = key
        return program[tick][engine][index]

    def key(node):
        return graph.info[node][:3]

    def version(node):
        lane = graph.info[node][3]
        return site(key(node)).operands[0][1][lane]

    def bind_operand(consumer, field, versions):
        record = site(consumer)
        position = record.fields.index(field)
        assert len(record.operands[position][1]) == len(versions)
        address = intervals[versions[0]][0]
        assert all(intervals[v][0] == address + i for i, v in enumerate(versions))
        slot(consumer)[field] = address
        record.operands[position] = address, tuple(versions)

    def bind_scalar(consumer, old, replacement):
        record = site(key(consumer))
        fields = [
            field
            for field, (_, versions) in zip(record.fields[1:], record.operands[1:])
            if versions == (version(old),)
        ]
        assert len(fields) == 1
        bind_operand(key(consumer), fields[0], [version(replacement)])

    parent_lane, leaf_lane = PORTS[header]
    previous_ports = {graph.preds[node][0][0] for node in roots}
    carry_consumers = defaultdict(set)
    literal_keys = {(11, "load", 1), (12, "load", 1)}
    literal_versions = {site(c).operands[0][1][0]: c for c in literal_keys}
    for carry in previous_ports:
        # P is produced by two nested FMAs. The inner FMA's selected intercept
        # has two lane-uniform affine arms. Follow each to its scalar literal.
        inner = graph.preds[carry][2][0]
        selector = graph.preds[inner][2][0]
        assert slot(key(carry))[0] == slot(key(inner))[0] == "multiply_add"
        assert slot(key(selector))[0] == "vselect"
        carry_consumers[key(inner)].add(key(carry))
        carry_consumers[key(selector)].add(key(inner))
        for arm, _ in graph.preds[selector][1:]:
            adjustment = graph.preds[arm][0][0]
            sum_node = graph.preds[adjustment][0][0]
            assert slot(key(arm))[0] == "vbroadcast"
            assert slot(key(adjustment))[0] == "-"
            assert slot(key(sum_node))[0] == "+"
            literal = site(key(sum_node)).operands[-1][1][0]
            assert literal in literal_versions
            carry_consumers[key(arm)].add(key(selector))
            carry_consumers[key(adjustment)].add(key(arm))
            carry_consumers[key(sum_node)].add(key(adjustment))
            carry_consumers[literal_versions[literal]].add(key(sum_node))

        address_uses = [node for node, edge in users[carry] if edge == attribution.ADDR]
        assert {node for node, edge in users[carry] if edge != attribution.ADDR} <= set(roots)
        demanded = [
            node for node in address_uses
            if any(roles.get(user, ())[:2] == ("node xor", 9) for user, _ in users[node])
        ]
        old, = demanded
        assert graph.info[old][3] == 7
        assert all(not users[user] for node in address_uses if node != old for user, _ in users[node])
        new, = [node for node in address_uses if graph.info[node][3] == parent_lane]
        (consumer, _), = users[old]
        bind_scalar(consumer, old, new)

    # Check whole-slot reaching uses of all retuned definitions. The affine
    # intercepts may change only through the identified carry chain.
    written_by = {
        value: producer
        for producer in carry_consumers
        for value in site(producer).operands[0][1]
    }
    for tick, bundle in enumerate(sites):
        for (engine, index), record in bundle.items():
            first_input = 0 if engine == "store" else 1
            for _, operands in record.operands[first_input:]:
                for value in operands:
                    if value in written_by:
                        producer = written_by[value]
                        assert (tick, engine, index) in carry_consumers[producer]
    assert {slot(c)[2] for c in literal_keys} == {345, 347}
    for literal in literal_keys:
        slot(literal)[2] += 7 - parent_lane

    restore_groups = defaultdict(dict)
    parity_groups = defaultdict(dict)
    dead = set()
    for leaf_address in roots:
        _, _, selector = (parent for parent, _ in graph.preds[leaf_address])
        parity = graph.preds[selector][0][0]
        assert slot(key(selector))[0] == "vselect"
        assert {user for user, _ in users[selector]} == {leaf_address}
        assert all(not users[user] for user, _ in users[parity] if user != selector)
        live_leaf, = [node for node, _ in users[leaf_address] if users[node]]
        assert graph.info[live_leaf][3] == 7
        (mix, _), = users[live_leaf]
        restored, = [parent for parent, _ in graph.preds[mix] if parent != live_leaf]
        assert graph.preds[parity][0][0] in {parent for parent, _ in graph.preds[restored]}
        assert slot(key(restored))[0] == "^"
        restore_groups[key(parity)][graph.info[parity][3]] = version(restored)
        parity_groups[key(leaf_address)][graph.info[leaf_address][3]] = version(parity)
        dead.add(key(selector))

        if leaf_lane == 0:
            instruction = slot(key(live_leaf))
            assert instruction[0] == "vload"
            payload = version(live_leaf)
            instruction[0] = "load"
            instruction[1] = intervals[payload][0]
            site(key(live_leaf)).operands[0] = instruction[1], (payload,)
        else:
            new, = [
                node for node, _ in users[leaf_address] if graph.info[node][3] == leaf_lane
            ]
            assert not users[new]
            bind_scalar(mix, live_leaf, new)

    assert len(dead) == 32
    for consumer, lanes in restore_groups.items():
        assert slot(consumer)[0] == "&"
        assert len(lanes) == (8 if consumer[1] == "valu" else 1)
        bind_operand(consumer, 2, [lanes[i] for i in range(len(lanes))])
    for consumer, lanes in parity_groups.items():
        assert slot(consumer)[0] == "multiply_add" and len(lanes) == 8
        bind_operand(consumer, 4, [lanes[i] for i in range(8)])

    # Retire two vector bias arms and their two scalar producers.
    setup = {(13, "flow", 0), (14, "alu", 11), (67, "valu", 5), (72, "valu", 5)}
    assert {tuple(slot(c)) for c in setup} == {
        ("add_imm", 298, 0, 9), ("-", 822, 298, 5),
        ("vbroadcast", 385, 822), ("-", 721, 385, 9),
    }
    dead.update(setup)
    deleted = {value for c in dead for value in site(c).operands[0][1]}
    for tick, bundle in enumerate(sites):
        for (engine, index), record in bundle.items():
            if (tick, engine, index) not in dead:
                first_input = 0 if engine == "store" else 1
                assert all(not deleted.intersection(v) for _, v in record.operands[first_input:])
    for tick, engine, index in dead:
        del sites[tick][engine, index]
    return program, sites, intervals


def place(program, sites, original_intervals, memory_edges):
    """Reschedule around the original clocks and recolor scratch by exact versions."""
    records = {(t, e, i): op for t, bundle in enumerate(sites) for (e, i), op in bundle.items()}
    instructions = {key: program[key[0]][key[1]][key[2]] for key in records}
    origins = {
        value: key for key, op in records.items() if key[1] != "store"
        for value in op.operands[0][1]
    }
    readers = defaultdict(list)
    predecessors = {}
    parents = {}

    def component(value):
        parents.setdefault(value, value)
        while parents[value] != value:
            parents[value] = parents[parents[value]]
            value = parents[value]
        return value

    for key, op in records.items():
        for _, versions in op.operands:
            for value in versions[1:]:
                parents[component(value)] = component(versions[0])
        first_input = 0 if key[1] == "store" else 1
        reads = set().union(*(vs for _, vs in op.operands[first_input:]))
        predecessors[key] = {origins[value]: 1 for value in reads if value > 0}
        for value in reads:
            readers[value].append(key)

    # Keep original symbolic memory order. The changed live payloads read the
    # exact old words, and any newly read padding has no downstream use.
    lookup = {(t, e, tuple(instructions[t, e, i])): (t, e, i) for t, e, i in records}
    for key, instruction in instructions.items():
        if key[1] == "load" and instruction[0] == "load":
            _, dest, address = instruction
            lookup[key[0], key[1], ("vload", dest - 7, address)] = key
    for at, engine, left, bt, other, right, lag in memory_edges:
        source, target = lookup[at, engine, tuple(left)], lookup[bt, other, tuple(right)]
        predecessors[target][source] = max(lag, predecessors[target].get(source, 0))

    # Some disjoint versions must keep the same relative word offset because a
    # later vector read packs them together. Maintain their overwrite order.
    tied = defaultdict(list)
    for value in set(origins) | {v for v in readers if v < 0}:
        tied[component(value), original_intervals[value][0]].append(value)
    for versions in tied.values():
        for before, after in pairwise(sorted(versions)):
            target = origins[after]
            if before > 0:
                predecessors[target][origins[before]] = 1
            for source in readers[before]:
                if source != target:
                    predecessors[target].setdefault(source, 0)

    successors = defaultdict(list)
    for key, parents in predecessors.items():
        for source, lag in parents.items():
            successors[source].append((key, lag))
    ready = defaultdict(list)
    earliest = defaultdict(int)
    times = {}
    for key, parents in predecessors.items():
        if not parents:
            heapq.heappush(ready[key[1]], (key[0], key))

    tick = 0
    while len(times) < len(records):
        issued = Counter()
        while True:
            batch = []
            for engine, capacity in problem.SLOT_LIMITS.items():
                queue = ready[engine]
                while issued[engine] < capacity and queue and queue[0][0] <= tick:
                    _, key = heapq.heappop(queue)
                    times[key] = tick
                    issued[engine] += 1
                    batch.append(key)
            if not batch:
                break
            for key in batch:
                for target, lag in successors[key]:
                    del predecessors[target][key]
                    earliest[target] = max(earliest[target], tick + lag)
                    if not predecessors[target]:
                        heapq.heappush(ready[target[1]], (max(target[0], earliest[target]), target))
        assert issued or any(ready.values())
        tick += 1

    allocated_sites = [{} for _ in range(tick)]
    bundles = [{} for _ in range(tick)]
    intervals = {v: [addr, 0, 0] for v, (addr, _, _) in original_intervals.items() if v < 0}
    for value, writer in origins.items():
        birth = 2 * times[writer] + 1
        intervals[value] = [original_intervals[value][0], birth, birth]
    for key, time in times.items():
        engine = key[1]
        row = bundles[time].setdefault(engine, [])
        record = records[key]
        allocated_sites[time][engine, len(row)] = record
        row.append(list(instructions[key]))
        first_input = 0 if engine == "store" else 1
        for _, versions in record.operands[first_input:]:
            for value in versions:
                intervals[value][2] = max(intervals[value][2], 2 * time)
    assigned = scratch_repack._place(allocated_sites, intervals, problem.SCRATCH_SIZE - 1)
    for time, bundle in enumerate(allocated_sites):
        for (engine, index), record in bundle.items():
            for field, (address, versions) in zip(record.fields, record.operands, strict=True):
                offset = assigned[versions[0]] - address
                assert all(assigned[v] - intervals[v][0] == offset for v in versions)
                bundles[time][engine][index][field] += offset

    # Independently decode the materialized bundles and compare every operand.
    actual, _ = scratch_repack._versions(bundles, problem.SCRATCH_SIZE - 1)
    decoded = {
        physical: symbolic
        for expected, physical_bundle in zip(allocated_sites, actual, strict=True)
        for key, record in expected.items() if key[0] != "store"
        for symbolic, physical in zip(
            record.operands[0][1], physical_bundle[key].operands[0][1], strict=True
        )
    }
    checked = 0
    for expected, physical_bundle in zip(allocated_sites, actual, strict=True):
        for key, record in expected.items():
            first = 0 if key[0] == "store" else 1
            for (_, symbolic), (_, physical) in zip(
                record.operands[first:], physical_bundle[key].operands[first:], strict=True
            ):
                assert tuple(max(0, v) for v in symbolic) == tuple(
                    decoded[v] if v > 0 else 0 for v in physical
                )
                checked += len(symbolic)
    return bundles, {"scratch_words": max(assigned.values()) + 1, "checked_reads": checked}


def compose(seven, eight):
    """Version one native startup prefix and branch on the runtime tree base."""
    assert seven[:4] == eight[:4]
    prefix = deepcopy(eight[:4])
    header_read, = [slot for slot in prefix[0]["load"] if slot[0] == "vload"]
    one, = [slot[1] for slot in prefix[1]["valu"] if slot[0] == "+" and slot[2] == slot[3]]
    predicate = problem.SCRATCH_SIZE - 1
    prefix[2].setdefault("alu", []).append(["&", predicate, header_read[1] + 4, one])
    start_seven = len(eight) + 1
    prefix.append({"flow": [["cond_jump", predicate, start_seven]]})
    eight_body, seven_body = deepcopy(eight[4:]), seven[4:]
    assert not eight_body[-1].get("flow")
    eight_body[-1]["flow"] = [["jump", start_seven + len(seven_body)]]
    return prefix + eight_body + seven_body, {7: prefix + seven_body, 8: prefix + eight_body}


def replay(program, header, expected_issues):
    model = LAYOUTS[header]

    class RecordingMachine(model.Machine):
        def __init__(self, memory):
            super().__init__(memory, program, model.DebugInfo({}), n_cores=model.N_CORES)
            self.executed = Counter()

        def step(self, bundle, core):
            self.executed.update({engine: len(slots) for engine, slots in bundle.items()})
            super().step(bundle, core)

    results = []
    for seed in SEEDS:
        random.seed(seed)
        tree = model.Tree.generate(10)
        inputs = model.Input.generate(tree, 256, 16)
        memory = model.build_mem_image(tree, inputs)
        assert memory[4] == header
        expected = list(model.reference_kernel2(memory.copy()))[-1]
        machine = RecordingMachine(memory)
        machine.enable_pause = machine.enable_debug = False
        machine.run()
        indices, values = memory[5:7]
        assert machine.mem[:indices] == expected[:indices]
        assert machine.mem[values:] == expected[values:]
        counts = dict(machine.executed)
        counts["arithmetic_lanes"] = counts["alu"] + 8 * counts["valu"]
        assert counts == expected_issues
        results.append({"seed": seed, "cycles": machine.cycle})
    return results


def issues(program):
    counts = Counter(engine for bundle in program for engine, slots in bundle.items() for _ in slots)
    return dict(counts) | {"arithmetic_lanes": counts["alu"] + 8 * counts["valu"]}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read_gzip(path):
    with gzip.open(path, "rt") as source:
        return json.load(source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, default=ARTIFACTS)
    parser.add_argument("--verify-committed", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    prove_coordinates()
    baseline = read_gzip(args.artifacts / "native-883.kernel.json.gz")["instrs"]
    alias = read_gzip(args.artifacts / "native-memory-edges.json.gz")
    arms, allocations = {}, {}
    for header in LAYOUTS:
        arms[header], allocations[header] = place(*rewrite(baseline, header), alias[str(header)])
    guarded, paths = compose(arms[7], arms[8])
    for bundle in guarded:
        assert all(len(slots) <= problem.SLOT_LIMITS[engine] for engine, slots in bundle.items())
    baseline_issues = issues(baseline)
    arm_issues = {header: issues(arms[header]) for header in LAYOUTS}
    guarded_issues = {header: issues(paths[header]) for header in LAYOUTS}
    report = {
        "baseline_sha256": digest(baseline),
        "guarded_sha256": digest(guarded),
        "memory_edges_sha256": digest(alias),
        "static_guarded_bundles": len(guarded),
        "baseline": {
            "issues": baseline_issues,
            "replays": {h: replay(baseline, h, baseline_issues) for h in LAYOUTS},
        },
        "specialized": {
            h: {"issues": arm_issues[h], "replays": replay(arms[h], h, arm_issues[h])}
            for h in LAYOUTS
        },
        "guarded": {
            h: {
                "arm_cycles": len(arms[h]),
                "allocation": allocations[h],
                "issues": guarded_issues[h],
                "replays": replay(guarded, h, guarded_issues[h]),
            }
            for h in LAYOUTS
        },
    }
    if args.verify_committed:
        assert guarded == read_gzip(args.artifacts / "guarded-924.kernel.json.gz")["instrs"]
        assert json.loads(json.dumps(report)) == json.loads((args.artifacts / "receipt.json").read_text())
    if args.out:
        args.out.write_bytes(gzip.compress(json.dumps({"instrs": guarded}, separators=(",", ":")).encode(), mtime=0))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
