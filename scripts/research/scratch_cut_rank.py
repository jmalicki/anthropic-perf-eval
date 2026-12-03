"""Generate a scratch-lifetime priority from nested minimum cuts of a strict SSA DAG."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
import hashlib
import heapq
import json
from pathlib import Path
import re


@dataclass(frozen=True)
class Value:
    """One value or group charged from its first definition to its last definition or use."""

    width: int
    defs: frozenset[int]
    uses: frozenset[int]
    live_in: bool = False
    live_out: bool = False


@dataclass(frozen=True)
class Graph:
    predecessors: dict[int, frozenset[int]]
    values: tuple[Value, ...]

    def __post_init__(self):
        operations = self.predecessors.keys()
        if any(type(op) is not int or op < 0 for op in operations):
            raise ValueError("operation IDs must be nonnegative integers")
        for op, parents in self.predecessors.items():
            if op in parents or parents - operations:
                raise ValueError(f"operation {op} has a self or unknown predecessor")
        for value in self.values:
            if type(value.width) is not int or value.width < 1:
                raise ValueError("scratch widths must be positive integers")
            if (value.defs | value.uses) - operations:
                raise ValueError("scratch value refers to an unknown operation")
            if type(value.live_in) is not bool or type(value.live_out) is not bool:
                raise ValueError("live_in and live_out must be booleans")
            if not (value.defs or value.live_in):
                raise ValueError("scratch value must have a definition or be a live-in")

    def check_rank(self, rank: list[int]) -> None:
        if (
            any(type(op) is not int for op in rank)
            or len(rank) != len(self.predecessors)
            or set(rank) != self.predecessors.keys()
        ):
            raise ValueError("rank must contain every operation ID exactly once")
        position = {op: i for i, op in enumerate(rank)}
        for op, parents in self.predecessors.items():
            if any(position[parent] >= position[op] for parent in parents):
                raise ValueError(f"rank violates a precedence into operation {op}")

    def source_rank(self) -> list[int]:
        """Break topological ties by source operation ID."""
        children = defaultdict(list)
        remaining = {op: len(parents) for op, parents in self.predecessors.items()}
        for op, parents in self.predecessors.items():
            for parent in parents:
                children[parent].append(op)
        ready = [op for op, count in remaining.items() if not count]
        heapq.heapify(ready)
        rank = []
        while ready:
            op = heapq.heappop(ready)
            rank.append(op)
            for child in children[op]:
                remaining[child] -= 1
                if remaining[child] == 0:
                    heapq.heappush(ready, child)
        if len(rank) != len(remaining):
            raise ValueError("precedence graph has a cycle and admits no strict topological order")
        return rank

    def modeled_peak(self, rank: list[int]) -> int:
        self.check_rank(rank)
        position = {op: i for i, op in enumerate(rank, 1)}
        events = [0] * (len(rank) + 2)
        for value in self.values:
            start = 0 if value.live_in else min(position[op] for op in value.defs)
            end = len(rank) + 1 if value.live_out else max((position[op] for op in value.defs | value.uses), default=0)
            if start < end:
                events[start] += value.width
                events[end] -= value.width
        live = peak = 0
        for delta in events:
            live += delta
            peak = max(peak, live)
        return peak


@dataclass(frozen=True)
class Cut:
    pinned_anchors: int
    prefix_size: int
    modeled_live_words: int


@dataclass(frozen=True)
class RankResult:
    rank: list[int]
    anchors: list[int]
    cuts: list[Cut]
    initial_modeled_peak_words: int
    ranked_modeled_peak_words: int


class CutNetwork:
    """Shared static capacities for a sequence of independently optimized cuts."""

    def __init__(self, graph: Graph):
        import numpy as np

        self.nodes = {op: i for i, op in enumerate(sorted(graph.predecessors))}
        self.source = len(self.nodes)
        self.sink = self.source + 1
        self.infinity = 1 + sum(value.width for value in graph.values)
        if self.infinity >= (1 << 63) or self.sink + 2 * len(graph.values) >= (1 << 31):
            raise ValueError("scratch-cut graph exceeds max-flow integer capacity or node limits")
        starts, ends, capacities = [], [], []

        def arc(a, b, capacity):
            starts.append(a)
            ends.append(b)
            capacities.append(capacity)

        arc(self.source, self.sink, 0)
        for op, parents in sorted(graph.predecessors.items()):
            for parent in sorted(parents):
                arc(self.nodes[op], self.nodes[parent], self.infinity)
        gate = self.sink + 1
        for value in graph.values:
            for definition in sorted(value.defs):
                arc(self.nodes[definition], gate, self.infinity)
            if value.live_in:
                arc(self.source, gate, self.infinity)
            for endpoint in sorted(value.defs | value.uses):
                arc(gate + 1, self.nodes[endpoint], self.infinity)
            if value.live_out:
                arc(gate + 1, self.sink, self.infinity)
            arc(gate, gate + 1, value.width)
            gate += 2
        self.arcs = (
            np.asarray(starts, dtype=np.int32),
            np.asarray(ends, dtype=np.int32),
            np.asarray(capacities, dtype=np.int64),
        )

    def minimum_prefix(self, inside: list[int], outside: list[int]) -> tuple[set[int], int]:
        from ortools.graph.python.max_flow import SimpleMaxFlow

        flow = SimpleMaxFlow()
        flow.add_arcs_with_capacity(*self.arcs)
        if inside:
            flow.add_arcs_with_capacity(
                [self.source] * len(inside), [self.nodes[op] for op in inside], [self.infinity] * len(inside)
            )
        if outside:
            flow.add_arcs_with_capacity(
                [self.nodes[op] for op in outside], [self.sink] * len(outside), [self.infinity] * len(outside)
            )
        status = flow.solve(self.source, self.sink)
        if status != flow.OPTIMAL:
            raise RuntimeError(f"scratch max flow failed: {status}")
        cost = flow.optimal_flow()
        if cost >= self.infinity:
            raise ValueError("anchor pins admit no predecessor-closed prefix")
        # Residual reachability gives the inclusion-minimal source side among minimum cuts.
        reached = set(flow.get_source_side_min_cut())
        return {op for op, node in self.nodes.items() if node in reached}, cost


def generate_rank(graph: Graph, rank: list[int], anchors: list[int], *, step: int = 1) -> RankResult:
    """Optimize cuts at every `step`th internal prefix of anchors ordered by the input rank."""
    graph.check_rank(rank)
    if type(step) is not int or step < 1:
        raise ValueError("anchor step must be a positive integer")
    if (
        any(type(op) is not int for op in anchors)
        or len(set(anchors)) != len(anchors)
        or set(anchors) - graph.predecessors.keys()
    ):
        raise ValueError("anchors must be distinct known operation IDs")
    position = {op: i for i, op in enumerate(rank)}
    anchors = sorted(anchors, key=position.__getitem__)
    network = CutNetwork(graph)
    previous: set[int] = set()
    selected_rank, cuts = [], []
    for split in range(step, len(anchors), step):
        prefix, words = network.minimum_prefix(anchors[:split], anchors[split:])
        if not previous <= prefix or any(graph.predecessors[op] - prefix for op in prefix):
            raise RuntimeError("minimum cut violated nesting or predecessor closure")
        selected_rank.extend(sorted(prefix - previous, key=position.__getitem__))
        previous = prefix
        cuts.append(Cut(split, len(prefix), words))
    selected_rank.extend(op for op in rank if op not in previous)
    return RankResult(selected_rank, anchors, cuts, graph.modeled_peak(rank), graph.modeled_peak(selected_rank))


REGISTER = re.compile(r"v(\d+)_([sv])\Z")
WIDTHS = {"scalar": 1, "vector": 8}
CONTROL = {"pause", "halt", "jump", "jump_indirect", "cond_jump", "cond_jump_rel"}


def parse_register(name: str) -> tuple[int, int]:
    if not isinstance(name, str) or (match := REGISTER.fullmatch(name)) is None:
        raise ValueError(f"unsupported SSA register spelling: {name!r}")
    return int(match[1]), 1 if match[2] == "s" else 8


def from_native(dump: dict) -> tuple[Graph, dict]:
    """Use explicit SSA data, precedence rows, disjoint vector groups and subprogram boundary."""
    ops = dump.get("ssa_ops")
    aliases = dump.get("vector_group_lanes")
    if not isinstance(ops, list) or not isinstance(aliases, dict):
        raise ValueError("native input requires ssa_ops and vector_group_lanes")
    groups = {int(root): tuple(lanes) for root, lanes in aliases.items()}
    if len(groups) != len(aliases) or any(root < 0 for root in groups):
        raise ValueError("native vector group IDs must be distinct nonnegative integers")
    owner = {}
    for root, lanes in groups.items():
        if len(lanes) != WIDTHS["vector"] or any(
            type(lane) is not int or lane < 0 or lane in owner or lane in groups for lane in lanes
        ):
            raise ValueError(f"unsupported overlapping, nested or incomplete vector alias group {root}")
        if len(set(lanes)) != len(lanes):
            raise ValueError(f"duplicate lane in vector alias group {root}")
        owner.update((lane, root) for lane in lanes)

    def root_of(register):
        return owner.get(register, register)

    boundary = dump.get("subprogram") or {}
    widths = {root: WIDTHS["vector"] for root in groups}
    widths.update((lane, WIDTHS["scalar"]) for lane in owner)

    def record(register, width):
        if widths.setdefault(register, width) != width:
            raise ValueError(f"inconsistent width for SSA register {register}")
        return register

    live_ins = {record(*parse_register(name)) for name in boundary.get("live_ins", {})}
    live_outs = {record(*parse_register(name)) for name in boundary.get("live_outs", {})}
    aux = defaultdict(set)
    for entry in dump.get("auxiliary_uses", []):
        aux[entry["op"]].update(record(*parse_register(name)) for name in entry.get("reads", []))
    predecessors, defs, use_registers = {}, {}, {}
    unplaced_operations = 0
    for op in ops:
        index = op["id"]
        if index in predecessors:
            raise ValueError(f"duplicate native SSA operation ID {index}")
        if op.get("opcode") in CONTROL:
            raise ValueError(f"unsupported native control flow at operation {index}")
        if op.get("keep_live"):
            raise ValueError(f"standalone keep_live at operation {index} needs exported auxiliary_uses")
        if op.get("cycle", -1) < 0:
            unplaced_operations += 1
        predecessors[index] = (
            set(op["dep_ids"])
            | {dep["source"] for dep in op.get("mem_deps", [])}
            | set(op.get("vselect_only_deps") or ())
            | set(op.get("fma_only_deps") or ())
        )
        if op["dest"] is not None:
            dest = record(*parse_register(op["dest"]))
            if dest in defs:
                raise ValueError(f"native SSA register {op['dest']} has multiple definitions")
            defs[dest] = index
        reads = set(aux.pop(index, ()))
        for operand in op["srcs"]:
            if "VReg" in operand:
                reg = operand["VReg"]
                if reg["width"] not in WIDTHS:
                    raise ValueError(f"unsupported operand width: {reg['width']!r}")
                reads.add(record(reg["id"], WIDTHS[reg["width"]]))
            elif set(operand) != {"Imm"}:
                raise ValueError(f"unsupported native operand at operation {index}: {operand!r}")
        use_registers[index] = reads
    if aux:
        raise ValueError("auxiliary uses refer to absent SSA operations")
    if any(root in defs and any(lane in defs for lane in lanes) for root, lanes in groups.items()):
        raise ValueError("unsupported native vector alias with both whole-value and lane definitions")
    # The native scratch ABI reserves scalar v0 as the implicit zero register.
    if 0 in widths and 0 not in defs and 0 not in owner and widths[0] == 1:
        live_ins.add(0)

    def definitions(register):
        if register in defs:
            return {defs[register]}
        if register in live_ins:
            return set()
        if register in owner and owner[register] in defs:
            return {defs[owner[register]]}
        if register in owner and owner[register] in live_ins:
            return set()
        if register in groups and all(lane in defs or lane in live_ins for lane in groups[register]):
            return {defs[lane] for lane in groups[register] if lane in defs}
        raise ValueError(f"register {register} has no exported definition, lane definitions or live-in")

    group_defs, group_uses = defaultdict(set), defaultdict(set)
    for register, op in defs.items():
        group_defs[root_of(register)].add(op)
    for op, registers in use_registers.items():
        for register in registers:
            predecessors[op].update(definitions(register))
            group_uses[root_of(register)].add(op)
    for register in live_outs:
        definitions(register)
    in_roots = {root_of(register) for register in live_ins}
    out_roots = {root_of(register) for register in live_outs}
    value_ids = group_defs.keys() | group_uses.keys() | in_roots | out_roots
    values = tuple(
        Value(
            widths[root], frozenset(group_defs[root]), frozenset(group_uses[root]), root in in_roots, root in out_roots
        )
        for root in sorted(value_ids)
    )
    placements = {
        reg["id"] for reg in dump.get("vregs") or () if reg.get("address") is not None and not reg.get("is_dead")
    }
    diagnostics = {
        "vector_groups_in_export": len(groups),
        "modeled_vector_groups": len(value_ids & groups.keys()),
        "operations_without_schedule_cycle": unplaced_operations,
        "roots_without_exported_address": len(value_ids - placements),
        "auxiliary_uses": "included" if "auxiliary_uses" in dump else "not exported",
        "physical_addresses_used_for_model": False,
    }
    return Graph({op: frozenset(parents) for op, parents in predecessors.items()}, values), diagnostics


def from_graph(data: dict) -> Graph:
    return Graph(
        {int(op): frozenset(parents) for op, parents in data["predecessors"].items()},
        tuple(
            Value(
                row["width"],
                frozenset(row["defs"]),
                frozenset(row["uses"]),
                row.get("live_in", False),
                row.get("live_out", False),
            )
            for row in data["values"]
        ),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="native scheduler export or explicit graph JSON")
    parser.add_argument("--initial-rank", type=Path, help="JSON operation IDs in strict topological order")
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--anchors", type=Path, help="JSON list of eligible cut anchor operation IDs")
    choice.add_argument("--anchor-stride", type=int, help="sample the initial rank at stride//2, then every stride")
    parser.add_argument("--anchor-step", type=int, default=1, help="optimize every nth anchor prefix")
    parser.add_argument("--output", type=Path, required=True, help="complete rank as a JSON list of operation IDs")
    parser.add_argument("--report", type=Path, help="cut costs, coverage and peak estimates as JSON")
    args = parser.parse_args()
    if args.anchor_stride is not None and args.anchor_stride < 1:
        parser.error("anchor stride must be positive")
    inputs = {path.resolve() for path in (args.input, args.initial_rank, args.anchors) if path is not None}
    outputs = [path.resolve() for path in (args.output, args.report) if path is not None]
    if len(set(outputs)) != len(outputs) or inputs.intersection(outputs):
        parser.error("rank and report outputs must be distinct paths outside the input files")
    try:
        source = args.input.read_bytes()
        data = json.loads(source)
        if "ssa_ops" in data:
            graph, diagnostics = from_native(data)
        else:
            graph, diagnostics = from_graph(data), {}
        rank = json.loads(args.initial_rank.read_text()) if args.initial_rank else graph.source_rank()
        if args.anchors:
            anchors = json.loads(args.anchors.read_text())
        else:
            stride = args.anchor_stride
            anchors = rank[stride // 2 :: stride]
        result = generate_rank(graph, rank, anchors, step=args.anchor_step)
    except (KeyError, TypeError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    args.output.write_text(json.dumps(result.rank) + "\n")
    if args.report:
        report = asdict(result)
        report.pop("rank")
        report.update(
            input_sha256=hashlib.sha256(source).hexdigest(),
            operation_count=len(result.rank),
            modeled_values=len(graph.values),
            native_input=diagnostics,
        )
        args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(
        f"{len(result.rank)} operations, {len(result.cuts)} exact cuts, modeled peak "
        f"{result.initial_modeled_peak_words} → {result.ranked_modeled_peak_words} words"
    )
    if diagnostics:
        print(
            f"Native input with {diagnostics['modeled_vector_groups']} modeled vector groups, "
            f"{diagnostics['operations_without_schedule_cycle']} unplaced operations and "
            f"{diagnostics['roots_without_exported_address']} roots without placement data. "
            f"Auxiliary reads {diagnostics['auxiliary_uses']}."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
