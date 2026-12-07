"""Check reduced STORE-to-LOAD price supports and an immutable child/parent bypass."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict, deque
from dataclasses import asdict, dataclass
import gzip
import hashlib
from itertools import groupby
import json
from pathlib import Path
import random
from typing import Any

import z3

import problem
from scripts.kernel_lift import CAP, LiftedKernel, check_schedule, scratch_edges
from scripts.research.retiming_price_certificate import Certificate, Graph, issue_resources, verify
from scripts.research.scratch_order_cut import decode
from upstream.tests import frozen_problem
from verification.memory_alias import KOp, MemLayout, SymbolicKernel, Z3Encoder


@dataclass(frozen=True)
class ChildParentTable:
    """Strided packet of two consecutive child words and one parent word."""

    first_index_offset: int
    first_parent: int
    records: int
    xor: int

    def __post_init__(self):
        for value in (self.first_index_offset, self.first_parent, self.records, self.xor):
            if type(value) is not int or value < 0:
                raise ValueError("child/parent table parameters must be nonnegative integers")
        if self.records == 0 or self.xor >= 2**32:
            raise ValueError("packet table requires a positive record count and a 32-bit XOR")

    def source_words(self, index_offset: int) -> tuple[int, int, int]:
        row, remainder = divmod(index_offset - self.first_index_offset, 3)
        if not 0 <= row < self.records or remainder:
            raise ValueError("expected an aligned child/parent record in the proved table")
        parent = self.first_parent + row
        return 2 * parent + 1, 2 * parent + 2, parent


@dataclass(frozen=True)
class ExtendedHeader(MemLayout):
    @property
    def forest_p(self) -> int:
        return 8

    def header(self) -> list[int]:
        return super().header() + [self.size]


def load_lanes_read(ops: list[KOp]) -> dict[int, set[int]]:
    """Identify LOAD lanes touched before replacement, with bundle-snapshot reads."""
    read_lanes = defaultdict(set)
    last_writer = {}
    for _, operations in groupby(ops, key=lambda op: op.cycle):
        writes = {}
        for op in operations:
            for word in op.reads:
                prev = last_writer.get(word)
                if prev is not None and prev.mem == "load":
                    read_lanes[prev.index].add(prev.writes.index(word))
            writes.update(dict.fromkeys(op.writes, op))
        last_writer.update(writes)
    return read_lanes


def surviving_store_words(operations: list[KOp], sources: set[int], destinations: set[int]) -> int:
    """Count original STORE operand lanes still at their old register when used."""
    written_at = defaultdict(list)
    for op in operations:
        for word in op.writes:
            written_at[word].append(op.cycle)
    retained = 0
    for source in sources:
        op = operations[source]
        if op.mem != "store":
            raise ValueError(f"operation {source} is not a STORE")
        for word in op.reads[1:]:
            writes = written_at[word]
            after_store = bisect_left(writes, op.cycle)
            retained += sum(
                after_store == len(writes) or writes[after_store] >= operations[load].cycle
                for load in destinations
                if operations[load].cycle > op.cycle
            )
    return retained


def prove_packet_table(
    sym: SymbolicKernel, destinations: set[int], live: dict[int, set[int]], table: ChildParentTable
) -> dict:
    """Check an immutable two-load forwarding plan for the table's first three lanes."""
    first = min(sym.ops[j].cycle for j in destinations)
    last = max(sym.ops[j].cycle for j in destinations)
    low = sym.layout.idx_p + table.first_index_offset
    region = set(range(low, low + 3 * table.records))
    versions = {}
    store_ops = set()
    for event in sym.events:
        if event.kind != "store" or sym.ops[event.op].cycle > last:
            continue
        if event.vset is None or any(sym.layout.region(address) == "tree" for address in event.vset):
            raise ValueError("the immutable tree may be written before the last packet use")
        overlap = event.vset & region
        if not overlap:
            continue
        address = sym.terms.const_value(event.addr)
        if (
            address is None
            or event.value is None
            or overlap != {address}
            or address in versions
            or sym.ops[event.op].cycle >= first
        ):
            raise ValueError("packet table does not have one unchanging version before its first use")
        versions[address] = event.value
        store_ops.add(event.op)
    if versions.keys() != region:
        raise ValueError("uninitialized packet table cells")

    expected_bases = set(range(low, low + 3 * table.records, 3))
    for j in destinations:
        op = sym.ops[j]
        if op.slot[0] != "vload" or op.mem_addr is None:
            raise ValueError(f"operation {j} is not a memory VLOAD")
        actual = sym.vsets.get(op.mem_addr)
        if not actual or not actual <= expected_bases:
            raise ValueError(f"operation {j} does not address aligned packet rows")

    encoder = Z3Encoder(sym.terms, sym.vsets, sym.layout)
    mismatches = []
    term_ids = set()
    for base in sorted(expected_bases):
        words = table.source_words(base - sym.layout.idx_p)
        if words[-1] < 0 or words[0] + 8 > sym.layout.n_nodes:
            raise ValueError("the immutable child VLOAD would run outside the tree")
        for lane, word in enumerate(words):
            actual = versions[base + lane]
            source = sym.terms.mem(sym.terms.const(sym.layout.forest_p + word))
            term_ids.update((actual, source))
            mismatches.append(
                encoder.encode(actual) != encoder.encode(source) ^ z3.BitVecVal(table.xor, 32, encoder.ctx)
            )
    solver = z3.Solver(ctx=encoder.ctx)
    solver.set(rlimit=2_000_000)
    dependencies = set().union(*(encoder.deps[term] for term in term_ids))
    solver.add(*(encoder.side[v] for v in sorted(dependencies) if v in encoder.side))
    solver.add(z3.Or(*mismatches))
    result = solver.check()
    if result != z3.unsat:
        raise ValueError(f"immutable packet equivalence is unproved ({result})")
    masks = Counter(tuple(sorted(live.get(j, ()))) for j in destinations)
    return {
        "table_stores": len(store_ops),
        "first_use": first,
        "last_use": last,
        "immutable_word_mismatch": "unsat",
        "loads_covered_by_three_words": sum(n for lanes, n in masks.items() if all(lane < 3 for lane in lanes)),
        "live_lane_counts": [[list(lanes), n] for lanes, n in sorted(masks.items())],
    }


def replay_witness(
    tape: list[dict], layout: MemLayout, operations: list[KOp], store: int, load: int, lane: int, seed: int
) -> dict:
    """Check the actual memory version and perturb one loaded live word."""
    parent, reader = operations[store], operations[load]
    if parent.mem != "store" or reader.slot[0] != "vload" or not 0 <= lane < reader.mem_width:
        raise ValueError("expected a STORE and a VLOAD lane")
    simulator: Any = frozen_problem if layout.forest_p == 7 else problem
    random.seed(seed)
    tree = simulator.Tree.generate(layout.forest_height)
    inputs = simulator.Input.generate(tree, layout.batch_size, layout.rounds)
    memory = simulator.build_mem_image(tree, inputs)
    baseline = simulator.Machine(memory, tape, simulator.DebugInfo({}), n_cores=1)
    counterfactual = simulator.Machine(memory, tape, simulator.DebugInfo({}), n_cores=1)
    for machine in (baseline, counterfactual):
        machine.enable_debug = machine.enable_pause = False
    prior: dict[int, int] = {}
    latest: dict[int, int] = {}
    address = old = value = None
    for tick, bundle in enumerate(tape):
        if tick <= reader.cycle:
            if tick == reader.cycle:
                address = baseline.cores[0].scratch[reader.slot[2]] + lane
                if latest.get(address) != store:
                    raise ValueError("selected STORE is not the concrete reaching memory version")
                old = prior[address]
                value = baseline.mem[address]
                if old == value:
                    raise ValueError("concrete witness does not distinguish the two memory versions")
            pending = {}
            for op in operations_by_store(bundle, tick, operations):
                base = baseline.cores[0].scratch[op.slot[1]]
                for offset in range(op.mem_width):
                    word = base + offset
                    if op.index == store:
                        prior[word] = pending.get(word, (None, baseline.mem[word]))[1]
                    pending[word] = op.index, baseline.cores[0].scratch[op.slot[2] + offset]
            latest.update({word: index for word, (index, _) in pending.items()})
        for machine in (baseline, counterfactual):
            machine.step(bundle, machine.cores[0])
        if tick == reader.cycle:
            destination = reader.writes[lane]
            if old is None or baseline.cores[0].scratch[destination] != value:
                raise ValueError("concrete replay disagrees with the load value")
            counterfactual.cores[0].scratch[destination] = old
    changed = [i - layout.val_p for i in range(layout.val_p, layout.size) if baseline.mem[i] != counterfactual.mem[i]]
    if address is None or not changed:
        raise ValueError("counterfactual did not change a final value")
    return {
        "seed": seed,
        "store": store,
        "load": load,
        "lane": lane,
        "old": old,
        "read": value,
        "address_from_indices": address - layout.idx_p,
        "changed_final_values": changed,
    }


def operations_by_store(bundle: dict, tick: int, operations: list[KOp]):
    """Get store op IDs in the bundle's physical issue order."""
    if bundle.get("store"):
        first = bisect_left(operations, tick, key=lambda op: op.cycle)
        last = bisect_left(operations, tick + 1, key=lambda op: op.cycle)
        return (op for op in operations[first:last] if op.mem == "store")
    return ()


def alternate_positive_path(successors: dict[int, list[tuple[int, int]]], source: int, target: int) -> bool:
    """Check whether a one-tick edge is implied by the other dependence rows."""
    frontier = deque([(source, False)])
    visited = {(source, False)}
    while frontier:
        node, advanced = frontier.popleft()
        for child, lag in successors.get(node, ()):
            if node == source and child == target:
                continue
            following = child, advanced or lag > 0
            if following == (target, True):
                return True
            if following not in visited:
                visited.add(following)
                frontier.append(following)
    return False


def audit(tape, frozen, cert, selected, cuts, table, witnesses, all_destinations: bool) -> dict:
    """Rebuild physical flow evidence and check prices on reduced dependence supports."""
    if not selected or not cuts:
        raise ValueError("the audit needs selected STOREs and at least one supported LOAD")
    decode(tape, split_binary=False)
    edges_by_load = defaultdict(set)
    all_store_load = set()
    memory_edges = {}
    header_reports = {}
    for layout in (frozen, ExtendedHeader(frozen.forest_height, frozen.batch_size, frozen.rounds)):
        sym = SymbolicKernel(tape, layout).run()
        live = load_lanes_read(sym.ops)
        kept = set()
        for source, _, load, lane, _ in sym.flows:
            all_store_load.add((source, load))
            if source in selected and lane in live.get(load, ()):
                edges_by_load[load].add(source)
                kept.add(load)
        if not cuts <= kept:
            raise ValueError(f"some supported loads have no live flow on header {layout.forest_p}")
        header_reports[layout.forest_p] = {
            "packet": prove_packet_table(sym, kept, live, table),
            "original_register_versions_surviving": surviving_store_words(sym.ops, selected, kept),
            "concrete": [
                replay_witness(tape, layout, sym.ops, row["store"], row["load"], row["lane"], row["seed"])
                for row in witnesses
                if row["header_words"] == layout.forest_p
            ],
        }
        for edge, lag in sym.mem_edges.items():
            memory_edges[edge] = max(lag, memory_edges.get(edge, 0))

    scratch, raw = scratch_edges(sym.ops)
    for edge, lag in memory_edges.items():
        scratch[edge] = max(lag, scratch.get(edge, 0))
    original = [op.cycle for op in sym.ops]
    if issues := check_schedule(LiftedKernel(sym.ops, scratch, len(memory_edges), sym, raw), original):
        raise ValueError(f"invalid source schedule: {issues[0]}")
    demand, capacity = issue_resources(((o.engine, o.slot) for o in sym.ops), CAP, cert.project_valu_shift)
    scratch_pinned = [[] for _ in sym.ops]
    for a, b in sorted(raw):
        scratch_pinned[b].append((a, 1))

    def deficit(edges):
        pred = [row.copy() for row in scratch_pinned]
        for a, b in sorted(edges):
            if (a, b) not in raw:
                pred[b].append((a, 1))
        result = verify(Graph(original, demand, pred, capacity, project_valu_shift=cert.project_valu_shift), cert)
        if result.deficit is None:
            raise ValueError("the horizon is already excluded by precedence")
        return result.deficit

    support = {(a, b) for b, sources in edges_by_load.items() for a in sources}
    successors = defaultdict(list)
    for (left, right), delay in scratch.items():
        successors[left].append((right, delay))
    cut_reports = {}
    for load in sorted(cuts):
        edges = {(a, load) for a in edges_by_load[load]}
        cut_reports[load] = {
            "deficit": deficit(edges),
            "without_source": {a: deficit(edges - {(a, load)}) for a, _ in sorted(edges)},
            "implied_by_other_full_graph_edges": [
                a for a, _ in sorted(edges) if alternate_positive_path(successors, a, load)
            ],
        }
    report = {
        "headers": header_reports,
        "scratch_only_deficit": deficit(()),
        "all_store_load_deficit": deficit(all_store_load),
        "store_producers": len({store for store, _ in all_store_load}),
        "live_support_deficit": deficit(support),
        "live_support_edges": len(support),
        "destinations": len(edges_by_load),
        "cuts": cut_reports,
    }
    if all_destinations:
        report["single_load_deficits"] = dict(
            sorted(Counter(deficit((a, b) for a in sources) for b, sources in edges_by_load.items()).items())
        )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path, help="physical kernel JSON or gzip")
    parser.add_argument("certificate", type=Path)
    parser.add_argument("manifest", type=Path, help="instruction digest, support IDs and concrete witnesses")
    parser.add_argument("--all-destinations", action="store_true", help="check each single-load support separately")
    args = parser.parse_args()
    try:
        raw = args.tape.read_bytes()
        if args.tape.suffix == ".gz":
            raw = gzip.decompress(raw)
        kernel = json.loads(raw)
        tape = kernel["instrs"]
        cert = Certificate.from_json(json.loads(args.certificate.read_bytes()))
        manifest = json.loads(args.manifest.read_bytes())
        digest = hashlib.sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
        if digest != manifest["instruction_sha256"]:
            raise ValueError("instruction digest does not match the manifest's physical operation IDs")
        table = ChildParentTable(**manifest["child_parent_table"])
        result = audit(
            tape,
            MemLayout.from_metadata(kernel),
            cert,
            set(manifest["stores"]),
            set(manifest["loads"]),
            table,
            manifest["witnesses"],
            args.all_destinations,
        )
    except (OSError, TypeError, KeyError, IndexError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({"instruction_sha256": digest, "table": asdict(table), **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
