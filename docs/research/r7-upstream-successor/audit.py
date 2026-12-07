"""Refute specific early R7 carriers with fixed-tree benchmark inputs."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from functools import cache
import gzip
from hashlib import sha256
import json
from pathlib import Path
import random

import problem
from scripts import lane_role_attribution as roles
from scripts.public_hash_trace import signatures
from scripts.public_kernel_archive import canonical
from upstream.tests import frozen_problem as frozen

MOD = 1 << 32
MASK = MOD - 1
C5 = frozen.HASH_STAGES[-1][1]
DONOR_SHA = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
NATIVE_PATH = Path("docs/research/interleaved-pooled-retiming/dual16-887.json.gz")


def undo_xor_right(word, shift):
    return word ^ (word >> shift) ^ ((word >> (2 * shift)) if 2 * shift < 32 else 0)


INVERSES = {shift: pow(1 + (1 << shift), -1, MOD) for shift in (3, 5, 12)}


def inverse_hash(word):
    """Invert the actual six hash stages in reverse order, modulo one machine word."""
    word = undo_xor_right(word ^ C5, 16)
    word = (word - frozen.HASH_STAGES[4][1]) * INVERSES[3] & MASK
    # Addition and XOR-left both admit low-to-high reconstruction. Each
    # iteration reveals the next at-most-nine-bit chunk of the input.
    current = 0
    for width in (9, 18, 27, 32):
        current = ((word ^ (current << 9)) - frozen.HASH_STAGES[3][1]) & ((1 << width) - 1)
    word = (current - frozen.HASH_STAGES[2][1]) * INVERSES[5] & MASK
    word = undo_xor_right(word ^ frozen.HASH_STAGES[1][1], 19)
    return (word - frozen.HASH_STAGES[0][1]) * INVERSES[12] & MASK


def reference_walk(tree, word, rounds):
    nodes, states = [], []
    node = 0
    for _ in range(rounds):
        nodes.append(node)
        word = frozen.myhash(word ^ tree.values[node])
        states.append(word)
        node = node * 2 + 1 + (word & 1)
        if node >= len(tree.values):
            node = 0
    return nodes, states


def choose_inputs(tree):
    """Cover all tuples of (D6 node, R6 parity, R7 parity, R8 parity)."""
    rng = random.Random(709)
    coverage = {}
    support = {}
    used = set()
    attempts = 0
    while len(coverage) < 512 or len(support) < 31:
        if attempts == 100_000:
            raise ValueError("witness search cap reached")
        attempts += 1
        initial = rng.randrange(1 << 30)
        nodes, states = reference_walk(tree, initial, 9)
        h5 = states[5]
        coordinate = (nodes[6], *(h & 1 for h in states[6:9]))
        if coordinate not in coverage and initial not in used:
            coverage[coordinate] = initial
            used.add(initial)
        for bit in sorted(set(range(1, 32)) - support.keys()):
            other_h5 = h5 ^ (1 << bit)
            other_input = other_h5
            for node in reversed(nodes[:6]):
                other_input = inverse_hash(other_input) ^ tree.values[node]
            if other_input >= 1 << 30 or other_input in used or initial in used:
                continue
            other_nodes, other_states = reference_walk(tree, other_input, 9)
            if other_nodes[6] != nodes[6] or other_states[5] != other_h5:
                continue
            if (states[6] ^ other_states[6]) & 1 != 1 or any(
                (a ^ b) & 1 for a, b in zip(states[7:9], other_states[7:9], strict=True)
            ):
                continue
            support[bit] = (initial, other_input)
            used.update((initial, other_input))
            break
    # Every SIMD group has eight distinct D6 prefixes and all eight low/suffix
    # combinations. Across the two batches every prefix sees every combination.
    first_d6 = (1 << 6) - 1
    corpus = [
        coverage[first_d6 + group * 8 + lane, digit >> 2, (digit >> 1) & 1, digit & 1]
        for phase in range(8)
        for group in range(8)
        for lane in range(8)
        for digit in [(phase + lane) % 8]
    ]
    matched = [value for _, value in sorted(coverage.items())]
    sensitivity = [word for bit in sorted(support) for word in support[bit]]
    while len(sensitivity) < 256:
        initial = rng.randrange(1 << 30)
        if initial not in used:
            sensitivity.append(initial)
            used.add(initial)
    return [matched[:256], matched[256:], sensitivity, corpus[:256], corpus[256:]], support, attempts


def read_tape(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt") as stream:
        record = json.load(stream)
    return record if isinstance(record, list) else record["instrs"]


def tape_sha(tape):
    return sha256(canonical(tape)).hexdigest()


class PhysicalTrace(roles.TraceMachine):
    """Record actual load words and data arms on top of the reaching-version tracer."""

    def __init__(self, memory, tape, layout, expected):
        super().__init__(memory, tape, layout, expected)
        self.arguments = {}
        self.selected = {}
        self.loads = {}
        self.load_counts = []
        self.writes = defaultdict(list)

    def arith_node(self, pc, engine, si, lane, op, preds, values):
        node = super().arith_node(pc, engine, si, lane, op, preds, values)
        self.arguments[node] = values
        return node

    def step(self, instr, core):
        first_new = len(self.g.kind)
        scratch = core.scratch
        loads = {}
        choices = {}
        self.load_counts.append(len(instr.get("load", ())))
        for opcode, address, value in instr.get("store", ()):
            width = 8 if opcode == "vstore" else 1
            for lane in range(width):
                self.writes[scratch[address] + lane].append((self.cycle, scratch[value + lane]))
        for issue, slot in enumerate(instr.get("load", ())):
            if slot[0] == "vload":
                address = scratch[slot[2]]
                loads[issue] = (address, tuple(self.mem[address : address + 8]))
            elif slot[0] == "load":
                address = scratch[slot[2]]
                loads[issue] = (address, (self.mem[address],))
            elif slot[0] == "load_offset":
                address = scratch[slot[2] + slot[3]]
                loads[issue] = (address, (self.mem[address],))
        for issue, slot in enumerate(instr.get("flow", ())):
            if slot[0] in ("vselect", "select"):
                width = 8 if slot[0] == "vselect" else 1
                choices[issue] = tuple(bool(scratch[slot[2] + lane]) for lane in range(width))
        super().step(instr, core)
        for node in range(first_new, len(self.g.kind)):
            kind, info = self.g.kind[node], self.g.info[node]
            if kind == "load":
                _, _, issue, lane, _, _ = info
                address, words = loads[issue]
                self.loads[node] = (address, words, lane)
            elif kind == "flow" and info[2] in choices:
                self.selected[node] = self.g.preds[node][1 if choices[info[2]][info[3]] else 2][0]


def capture(tape, tree, initial, abi):
    tree = abi.Tree(10, tree.values)
    inputs = abi.Input([0] * 256, initial, 16)
    memory = abi.build_mem_image(tree, inputs)
    expected, output = signatures(tree, inputs)
    tree_base, index_base, value_base = memory[4:7]

    def region(address):
        if address < tree_base:
            return "header"
        if address < index_base:
            return "tree"
        if address < value_base:
            return "indices"
        if address < value_base + 256:
            return "values"
        return "extra"

    trace = PhysicalTrace(memory, tape, region, expected)
    trace.run()
    if trace.mem[value_base : value_base + 256] != output:
        raise ValueError(f"wrong final Values for {abi.__name__}")
    if abi is problem:
        replay = problem.Machine(memory, tape, problem.DebugInfo({}))
        replay.enable_pause = replay.enable_debug = False
        replay.run()
        if (replay.mem, replay.cycle) != (trace.mem, trace.cycle):
            raise ValueError("local simulator disagrees with traced execution")

    graph = trace.g
    walks = [reference_walk(tree, word, 16) for word in initial]
    mixes = defaultdict(set)
    hash_issues = defaultdict(list)
    final_hash = {"tail lazy XOR", "tail true from e^C5", "tail true from shift^C5"}
    for op, matches in trace.sigs.items():
        for label, rnd, item in matches:
            if label in final_hash and rnd in (5, 6):
                hash_issues[rnd, item].append(graph.info[op][-1][0])
            if rnd not in (5, 6, 7, 8, 9) or not label.startswith("node ") or label == "node repair":
                continue
            node = tree.values[walks[item][0][rnd]]
            if label == "node lazy and encoded":
                node ^= C5
            arguments = trace.arguments[op]
            if arguments.count(node) != 1:
                raise ValueError((label, rnd, item, arguments))
            mixes[rnd, item].add(graph.preds[op][arguments.index(node)][0])

    @cache
    def load_of(node):
        if graph.kind[node] == "load":
            return node
        if node in trace.selected:
            return load_of(trace.selected[node])
        if node in trace.arguments:
            op = graph.info[node][4]
            args = trace.arguments[node]
            if op == "vbroadcast":
                return load_of(graph.preds[node][0][0])
            for lane, arg in enumerate(args):
                if (op in ("+", "|", "^") and arg == 0) or (op == "^" and arg == C5):
                    return load_of(graph.preds[node][1 - lane][0])
        raise ValueError(f"expected a loaded payload at node {node}")

    @cache
    def ancestors(node):
        if graph.kind[node] in ("init", "const", "load"):
            return frozenset((node,))
        parents = [trace.selected[node]] if node in trace.selected else [p for p, _ in graph.preds[node]]
        return frozenset((node,)).union(*(ancestors(parent) for parent in parents))

    def parent(node, edge):
        (origin,) = [p for p, e in graph.preds[node] if e == edge]
        return origin

    def coordinate(item, rnd):
        (node,) = mixes[rnd, item]
        return load_of(node)

    rows = []
    for item, (nodes, states) in enumerate(walks):
        recorded = {r: coordinate(item, r) for r in (5, 6, 7, 8, 9)}
        p5 = trace.loads[recorded[5]]
        p7 = trace.loads[recorded[7]]
        p9 = trace.loads[recorded[9]]
        raw9 = p9[0] + (p9[2] if graph.info[recorded[9]][4] == "vload" else 0)
        if raw9 - tree_base != nodes[9]:
            raise ValueError((abi.__name__, item, raw9, nodes[9]))
        if graph.info[recorded[8]][-1] != graph.info[recorded[7]][-1]:
            raise ValueError("R8 did not consume the same VLOAD issue")
        p7_word = parent(recorded[7], roles.ADDR)
        p9_word = parent(recorded[9], roles.ADDR)
        source = None
        if graph.kind[p7_word] == "load":
            store = parent(p7_word, roles.DATA)
            if graph.kind[store] == "store":
                payload = parent(store, roles.DATA)
                if graph.kind[payload] == "load":
                    source = trace.loads[payload]
                    if source[0] != p5[0] or source[1][source[2]] != p7[0]:
                        raise ValueError("the pointer route did not forward the recorded D5 lane")
        r9_uses_pointer = p7_word in ancestors(p9_word)
        rows.append(
            dict(
                item=item,
                prefix=nodes[6],
                low=(states[6] & 1),
                suffix=[states[7] & 1, states[8] & 1],
                h5=states[5],
                d5_start=p5[0] - tree_base,
                d5_fields=p5[1],
                d6_child=tree.values[nodes[6]],
                d7_start=p7[0] - tree_base,
                d7_fields=p7[1],
                d7_demand=[p7[2], trace.loads[recorded[8]][2]],
                d9_node=raw9 - tree_base,
                r9_uses_pointer=r9_uses_pointer,
                pointer_origin=source[2] if source is not None else None,
                pointer_route=graph.info[p7_word][4],
                d5_tick=graph.info[recorded[5]][-1][0],
                r7_issue=graph.info[recorded[7]][-1],
                h5_ready=min(hash_issues[5, item]) + 1,
                h6_issue=min(hash_issues[6, item]),
            )
        )
    if len(trace.load_counts) != trace.cycle:
        raise ValueError("executed load calendar does not agree with counted cycles")
    return dict(
        cycles=trace.cycle,
        ports=trace.issued,
        rows=rows,
        loads=trace.load_counts,
        writes=dict(trace.writes),
        entry=memory,
        changed_protected_words=sum(a != b for a, b in zip(memory[:index_base], trace.mem[:index_base], strict=True)),
    )


def paired_words(traces):
    """Recover each half's six independent root/child words from the real consumers."""
    grouped = defaultdict(lambda: defaultdict(dict))
    starts = defaultdict(set)
    for trace in traces:
        for row in trace["rows"]:
            bucket = grouped[row["prefix"]][row["low"]]
            address = row["d7_start"]
            starts[row["prefix"]].add(address)
            for lane in row["d7_demand"]:
                word = address + lane
                value = row["d7_fields"][lane]
                if bucket.setdefault(word, value) != value:
                    raise ValueError("inconsistent live payload")
    result = {}
    for prefix, halves in sorted(grouped.items()):
        if tuple(sorted(map(len, halves.values()))) != (3, 3):
            raise ValueError("missing live sibling fields")
        live = halves[0] | halves[1]
        covering = [base for base in starts[prefix] if all(base <= address < base + 8 for address in live)]
        if len(live) != 6 or len(covering) != 1:
            raise ValueError("need exactly one original load window covering both payloads")
        result[prefix] = covering[0], live
    return result


def check_pairs(traces):
    rows = [row for trace in traces[:2] for row in trace["rows"]]
    index = {(row["prefix"], row["low"], tuple(row["suffix"])): row for row in rows}
    if len(index) != 512:
        raise ValueError("incomplete prefix and suffix coverage")
    pairs = [(row, index[prefix, 1, suffix]) for (prefix, low, suffix), row in index.items() if low == 0]

    def compare(a, b):
        held = ("prefix", "suffix", "d5_start", "d5_fields", "d6_child")
        if any(a[k] != b[k] for k in held) or a["low"] == b["low"]:
            raise ValueError({k: (a[k], b[k]) for k in held if a[k] != b[k]})
        if abs(b["d7_start"] - a["d7_start"]) != 4 or abs(b["d9_node"] - a["d9_node"]) != 4:
            raise ValueError("late decision did not change both actual read starts")
        if not a["r9_uses_pointer"] or not b["r9_uses_pointer"]:
            raise ValueError("D9 does not carry the physical D7 start")

    for a, b in pairs:
        compare(a, b)
    sensitivity = traces[2]["rows"][:62]
    for bit, (a, b) in enumerate(zip(sensitivity[::2], sensitivity[1::2], strict=True), 1):
        compare(a, b)
        if a["h5"] ^ b["h5"] != 1 << bit:
            raise ValueError("not a single-bit upstream perturbation")
    return pairs


def early_matching(trace, wanted, oracle_high, free_load_slots=False):
    """Match variable legal read dates into the old LOAD calendar."""
    from ortools.graph.python import max_flow

    capacity = [2 - count for count in trace["loads"]]
    clocks = {row["r7_issue"] for row in trace["rows"]}
    if len(clocks) != len(trace["rows"]):
        raise ValueError("distinct original LOAD issues required")
    released_loads = Counter(tick for tick, _ in clocks)
    for tick, count in released_loads.items():
        capacity[tick] += count
    if any(not 0 <= count <= 2 for count in capacity):
        raise ValueError("distinct original LOAD issues required")
    if free_load_slots:
        capacity = [2] * len(capacity)
    graph = max_flow.SimpleMaxFlow()
    jobs = len(trace["rows"])
    source = jobs + trace["cycles"]
    sink = source + 1
    versions = {}

    def versions_of(addr):
        if addr not in versions:
            words = dict(trace["writes"].get(addr, ()))
            events = sorted(words.items())
            versions[addr] = ([-1] + [t for t, _ in events], [trace["entry"][addr]] + [v for _, v in events])
        return versions[addr]

    def correct(tick, address, expect):
        clocks, words = versions_of(address)
        return words[bisect_left(clocks, tick) - 1] == expect

    for tick, room in enumerate(capacity):
        if room:
            graph.add_arc_with_capacity(jobs + tick, sink, room)
    legal = {}
    producer_misses = {}
    for item, row in enumerate(trace["rows"]):
        graph.add_arc_with_capacity(source, item, 1)
        base, words = wanted[row["prefix"]]
        base += trace["entry"][4]
        if base < 0 or base + 8 > len(trace["entry"]):
            raise ValueError("paired VLOAD width leaves memory")
        earliest = row["d5_tick"] + 1 if oracle_high else max(row["d5_tick"] + 1, row["h5_ready"])
        legal[item] = [
            tick
            for tick in range(earliest, row["h6_issue"] + 1)
            if capacity[tick] and all(correct(tick, trace["entry"][4] + off, word) for off, word in words.items())
        ]
        if free_load_slots and not legal[item]:
            first_ready = next(
                (
                    tick
                    for tick in range(earliest, trace["cycles"])
                    if all(correct(tick, trace["entry"][4] + off, word) for off, word in words.items())
                ),
                None,
            )
            producer_misses[item] = dict(earliest=earliest, deadline=row["h6_issue"], first_ready=first_ready)
        for tick in legal[item]:
            graph.add_arc_with_capacity(item, jobs + tick, 1)
    if graph.solve(source, sink) != graph.OPTIMAL:
        raise ValueError("failed to compute a maximum early-load matching")
    assignment = {}
    for arc in range(graph.num_arcs()):
        job, tick = graph.tail(arc), graph.head(arc) - jobs
        if job < jobs and 0 <= tick < trace["cycles"] and graph.flow(arc):
            assignment[job] = tick
    if (
        len(assignment) != graph.optimal_flow()
        or any(tick not in legal[item] for item, tick in assignment.items())
        or any(count > capacity[tick] for tick, count in Counter(assignment.values()).items())
    ):
        raise ValueError("invalid matching receipt")
    # Recompute the capacity of this deficient set from its legal clock
    # neighborhoods instead of accepting the solver's objective alone.
    deficient = sorted(node for node in graph.get_source_side_min_cut() if node < jobs)
    neighborhood = {tick for item in deficient for tick in legal[item]}
    available = sum(capacity[tick] for tick in neighborhood)
    if len(deficient) - available != jobs - len(assignment):
        raise ValueError("invalid Hall witness")
    return dict(
        matched=len(assignment),
        deficient_items=deficient,
        neighborhood_slots=available,
        neighborhood_ticks=sorted(neighborhood),
        producer_misses=producer_misses,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("donor", type=Path)
    parser.add_argument("--native", type=Path, default=NATIVE_PATH)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    donor = read_tape(args.donor)
    if tape_sha(donor) != DONOR_SHA:
        raise ValueError("not the manifest-pinned public 861 tape")
    native = read_tape(args.native)
    rng_state = random.getstate()
    try:
        random.seed(861)
        tree = frozen.Tree.generate(10)
    finally:
        random.setstate(rng_state)
    batches, support, attempts = choose_inputs(tree)
    inputs = dict(
        tree_seed=861,
        input_seed=709,
        attempts=attempts,
        batch_input_sha=[sha256(json.dumps(batch, separators=(",", ":")).encode()).hexdigest() for batch in batches],
        sensitivities=support,
    )
    results = {"inputs": inputs, "sources": {}}
    for label, tape, abi in (
        ("donor-frozen7", donor, frozen),
        ("native-frozen7", native, frozen),
        ("native-local8", native, problem),
    ):
        traces = [capture(tape, tree, batch, abi) for batch in batches]
        if label.startswith("native") and any(trace["changed_protected_words"] for trace in traces):
            raise ValueError("native replay changed the protected header/tree frame")
        pairs = check_pairs(traces)
        words = paired_words(traces[:2])
        mixed_words = paired_words(traces[3:])
        if words != mixed_words:
            raise ValueError("matched and mixed corpora disagree on the staged sibling payload")
        results["sources"][label] = dict(
            tape_sha=tape_sha(tape),
            cuts=len(pairs),
            distinct_d6_prefixes=len(words),
            r7_delta=dict(Counter(b["d7_start"] - a["d7_start"] for a, b in pairs)),
            r9_delta=dict(Counter(b["d9_node"] - a["d9_node"] for a, b in pairs)),
            origin_fields=dict(Counter(row["pointer_origin"] for trace in traces[:2] for row in trace["rows"])),
            reduced_sensitivity=[
                dict(
                    bit=bit,
                    h5=(a["h5"], b["h5"]),
                    prefix=a["prefix"],
                    r7=(a["d7_start"], b["d7_start"]),
                    r9=(a["d9_node"], b["d9_node"]),
                )
                for bit, (a, b) in enumerate(zip(traces[2]["rows"][:62:2], traces[2]["rows"][1:62:2], strict=True), 1)
            ],
            batches=[
                dict(
                    cycles=trace["cycles"],
                    ports=trace["ports"],
                    changed_protected_words=trace["changed_protected_words"],
                )
                for trace in traces
            ],
            early_read=[
                dict(
                    oracle_high=early_matching(trace, words, True),
                    after_r5_hash=early_matching(trace, words, False),
                    no_competing_loads_after_r5=early_matching(trace, words, False, free_load_slots=True),
                )
                for trace in traces[3:]
            ],
        )
    args.output.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
