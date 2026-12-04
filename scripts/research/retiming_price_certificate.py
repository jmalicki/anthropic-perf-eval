"""Verify sparse integer resource prices for a fixed-dependence physical retiming."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from scripts.kernel_lift import CAP, NON_SHIFTABLE, VLEN, KOp, condense, scratch_edges
from scripts.research.retiming_thresholds import projected_implications
from scripts.research.scratch_order_cut import straight_line_slot_effects


def integer(value, description, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{description} must be an integer >= {minimum}")
    return value


@dataclass(frozen=True)
class Price:
    resource: str
    start: int
    stop: int
    weight: int = 1


@dataclass(frozen=True)
class Certificate:
    horizon: int
    earlier: int
    later: int
    prices: tuple[Price, ...]
    project_valu_shift: bool = False

    def __post_init__(self):
        if type(self.project_valu_shift) is not bool:
            raise ValueError("project_valu_shift must be a boolean")

    @classmethod
    def from_json(cls, data):
        return cls(
            data["horizon"],
            data["earlier"],
            data["later"],
            tuple(Price(**row) for row in data["prices"]),
            data.get("project_valu_shift", False),
        )


def issue_resources(issues, capacities, project_valu_shift):
    """Physical resource demands with optional synchronous VALU-to-ALU encoding."""
    if not project_valu_shift:
        return [{engine: 1} for engine, _ in issues], capacities
    lanes = "arithmetic lanes"
    if lanes in capacities or not {"alu", "valu"} <= capacities.keys():
        raise ValueError("vector shift projection requires separate ALU and VALU capacities")
    projected = []
    for engine, slot in issues:
        straight_line_slot_effects(engine, slot)
        demand = {}
        if engine == "valu":
            demand[lanes] = VLEN
            if slot[0] in NON_SHIFTABLE:
                demand["valu"] = 1
        else:
            demand[engine] = 1
            if engine == "alu":
                demand[lanes] = 1
        projected.append(demand)
    return projected, {**capacities, lanes: capacities["alu"] + VLEN * capacities["valu"]}


def retiming_edges(ops, memory_edges, *, rename_scratch):
    edges, raw = scratch_edges(ops)
    if rename_scratch:
        edges = {edge: edges[edge] for edge in raw}
    for edge, lag in memory_edges:
        edges[edge] = max(lag, edges.get(edge, 0))
    return edges


def expand_binary_lanes(graph):
    """Expand binary vectors while retaining physical per-word and memory dependencies."""
    ops = []
    groups = []
    for op in graph.ops:
        first = len(ops)
        if op.engine != "valu" or op.slot[0] in NON_SHIFTABLE:
            ops.append(replace(op, index=first))
        else:
            opcode, dest, left, right = op.slot
            for lane in range(VLEN):
                reads = [left + lane, right + lane]
                word = dest + lane
                ops.append(KOp(len(ops), op.cycle, "alu", [opcode, word, *reads], reads, [word]))
        groups.append(tuple(range(first, len(ops))))

    edges, raw = scratch_edges(ops)
    memory = {}
    for (a, b), lag in graph.memory.items():
        edge = groups[a][0], groups[b][0]
        memory[edge] = lag
        edges[edge] = max(lag, edges.get(edge, 0))
        if (a, b) in graph.raw:
            raw.add(edge)
    return ops, edges, raw, memory, groups


def independent_lane_issues(graph, demand, *, rename_scratch=False):
    """Relax binary vector issues into eight independently timed lane demands.

    Charging scalarized lanes only against combined throughput admits both an
    intact vector and any legal interleaving of its scalar instructions.
    """
    ops, edges, raw, memory, groups = expand_binary_lanes(graph)
    if rename_scratch:
        edges = {edge: lag for edge, lag in edges.items() if edge in raw or edge in memory}
    relaxed_demand = []
    for indices, resources in zip(groups, demand, strict=True):
        relaxed_demand.extend([{"arithmetic lanes": 1}] * VLEN if len(indices) > 1 else [resources])
    return ops, edges, relaxed_demand


@dataclass(frozen=True)
class Graph:
    """Original issue ticks, fixed multi-resource issue demands and minimum-lag edges."""

    cycles: list[int]
    demand: list[dict[str, int]]
    predecessors: list[list[tuple[int, int]]]
    capacities: dict[str, int]
    domains: list[tuple[int, int] | None] | None = None
    project_valu_shift: bool = False

    def __post_init__(self):
        if type(self.project_valu_shift) is not bool:
            raise ValueError("project_valu_shift must be a boolean")
        n = len(self.cycles)
        if n == 0 or len(self.demand) != n or len(self.predecessors) != n:
            raise ValueError("cycle, cost and preds must cover the same nonempty operation list")
        if self.domains is not None and len(self.domains) != n:
            raise ValueError("bounds must cover every operation")
        if not self.capacities:
            raise ValueError("at least one resource is required")
        for name, capacity in self.capacities.items():
            if not isinstance(name, str) or not name:
                raise ValueError("resource names must be nonempty strings")
            integer(capacity, f"capacity of {name}")
        for job, (tick, resources, preds) in enumerate(zip(self.cycles, self.demand, self.predecessors, strict=True)):
            integer(tick, f"source tick of operation {job}")
            for name, amount in resources.items():
                if name not in self.capacities:
                    raise ValueError(f"unknown resource {name!r} at operation {job}")
                integer(amount, f"resource demand at operation {job}")
            for pred, lag in preds:
                if integer(pred, f"predecessor of operation {job}") >= n:
                    raise ValueError(f"unknown predecessor {pred} at operation {job}")
                integer(lag, f"latency into operation {job}")
            if self.domains is not None and (bound := self.domains[job]) is not None:
                low, high = bound
                if integer(low, f"lower bound of operation {job}") > integer(high, f"upper bound of operation {job}"):
                    raise ValueError(f"reversed bounds for operation {job}")

    @classmethod
    def from_json(cls, data, *, project_valu_shift=False):
        if "instrs" in data:
            return cls.from_tape(data, project_valu_shift=project_valu_shift)
        capacities = data.get("capacity", CAP)
        if "ops" in data and "edges" in data:
            # The checked graph export from scripts.kernel_lift.
            ops = data["ops"]
            preds = [[] for _ in ops]
            for source, dest, lag in data["edges"]:
                if integer(dest, "edge destination") >= len(ops):
                    raise ValueError(f"unknown edge destination {dest}")
                preds[dest].append((source, lag))
            demand, capacities = issue_resources(
                ((op["engine"], op.get("slot")) for op in ops), capacities, project_valu_shift
            )
            return cls([op["cycle"] for op in ops], demand, preds, capacities, data.get("bounds"), project_valu_shift)
        if project_valu_shift:
            raise ValueError("to project VALU shifts, supply the original tape or its opcode-bearing lifted graph")
        return cls(data["cycle"], data["cost"], data["preds"], capacities, data.get("bounds"))

    @classmethod
    def from_tape(cls, data, *, project_valu_shift=False, independent_lanes=False, dependency_scope="physical"):
        if independent_lanes and not project_valu_shift:
            raise ValueError("independent lane clocks require projected VALU shifts")
        if "relaxed_scratch" in data:
            raise ValueError("expected a machine-legal source tape")
        if dependency_scope not in ("physical", "renamed", "scratch-dataflow"):
            raise ValueError("unknown dependency scope")
        if dependency_scope == "scratch-dataflow":
            # This lower bound deliberately admits every possible memory ordering.
            # Recover scratch operand versions without running memory alias analysis.
            from scripts.research.constant_issue_repair import checked_ops

            graph = SimpleNamespace(ops=checked_ops(data), memory={}, edges={}, raw=set())
        else:
            from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
            from verification.memory_alias import MemLayout

            frozen = MemLayout.from_metadata(data)
            if "n_nodes" in data and (type(data["n_nodes"]) is not int or data["n_nodes"] != frozen.n_nodes):
                raise ValueError("n_nodes must match the lifted complete benchmark tree")
            extended = ExtendedHeader(frozen.forest_height, frozen.batch_size, frozen.rounds)
            graph = lift_tape(data["instrs"], [frozen, extended])
        ops, edges = graph.ops, graph.edges
        demand, capacities = issue_resources(((op.engine, op.slot) for op in ops), CAP, project_valu_shift)
        rename_scratch = dependency_scope != "physical"
        if independent_lanes:
            ops, edges, demand = independent_lane_issues(graph, demand, rename_scratch=rename_scratch)
        elif rename_scratch:
            edges = retiming_edges(ops, graph.memory.items(), rename_scratch=True)
        preds = [[] for _ in ops]
        for (source, dest), lag in edges.items():
            preds[dest].append((source, lag))
        return cls([op.cycle for op in ops], demand, preds, capacities, project_valu_shift=project_valu_shift)


@dataclass(frozen=True)
class Result:
    status: str
    priced_capacity: int
    minimum_priced_work: int | None
    deficit: int | None
    operations: int
    coissue_groups: int
    varying_thresholds: int
    projected_implications: int
    maximum_flow: int | None


def price_curves(capacities, certificate):
    changes = defaultdict(Counter)
    supply = 0
    for price in certificate.prices:
        if price.resource not in capacities:
            raise ValueError(f"unknown priced resource {price.resource!r}")
        start, stop = integer(price.start, "price start"), integer(price.stop, "price stop")
        if not start < stop <= certificate.horizon:
            raise ValueError(f"price interval {start}..{stop} lies outside the horizon or is empty")
        weight = integer(price.weight, "price weight", 1)
        changes[price.resource][start] += weight
        changes[price.resource][stop] -= weight
        supply += (stop - start) * weight * capacities[price.resource]
    curves = {}
    for resource, deltas in changes.items():
        ticks, values, steps = [], [], []
        current = 0
        for tick, step in sorted(deltas.items()):
            if step:
                current += step
                ticks.append(tick)
                values.append(current)
                steps.append(step)
        curves[resource] = ticks, values, steps
    return supply, curves


def collapse(graph, certificate):
    # Reuse the physical graph lifter's zero-lag SCC handling, reconstructing
    # the topology from actual precedence rows rather than trusting exported orders.
    edges = {}
    for job, preds in enumerate(graph.predecessors):
        for pred, lag in preds:
            edge = pred, job
            edges[edge] = max(lag, edges.get(edge, 0))
    groups = condense(SimpleNamespace(n=len(graph.cycles), edges=edges))
    lower, upper, demand = [], [], []
    for members in groups.members:
        candidates = [
            (
                max(0, graph.cycles[i] - certificate.earlier),
                min(certificate.horizon - 1, graph.cycles[i] + certificate.later),
            )
            for i in members
        ]
        lo, hi = max(a for a, _ in candidates), min(b for _, b in candidates)
        if graph.domains is not None:
            for i in members:
                bound = graph.domains[i]
                if bound is not None:
                    lo, hi = max(lo, bound[0]), min(hi, bound[1])
        lower.append(lo)
        upper.append(hi)
        grouped = Counter()
        for i in members:
            grouped.update(graph.demand[i])
        demand.append(grouped)
    for job in groups.order:
        for pred, lag in groups.preds[job]:
            lower[job] = max(lower[job], lower[pred] + lag)
    for job in reversed(groups.order):
        for child, lag in groups.succs[job]:
            upper[job] = min(upper[job], upper[child] - lag)
    return groups, lower, upper, demand


def threshold_costs(lower, upper, demand, curves):
    base = 0
    coefficients = Counter()
    for job, (lo, hi, resources) in enumerate(zip(lower, upper, demand, strict=True)):
        for resource, amount in resources.items():
            if resource not in curves or not amount:
                continue
            ticks, prices, steps = curves[resource]
            end = bisect_right(ticks, hi)
            if end:
                base += amount * prices[end - 1]
            for i in range(bisect_right(ticks, lo), end):
                coefficients[job, ticks[i] - 1] -= amount * steps[i]
    return base, {key: value for key, value in coefficients.items() if value}


def _verified_cut(coefficients, edges, *, recover_clocks=False):
    """Check a feasible integer flow and its equal-capacity cut by explicit arithmetic."""
    from scripts.research.retiming_price_flow import PriceFlow

    network = PriceFlow(coefficients, edges)
    network.solve()
    value, thresholds = network.checked_solution(recover_thresholds=recover_clocks)
    return value, network.implications, thresholds


def verified_flow(coefficients, edges):
    value, count, _ = _verified_cut(coefficients, edges)
    return value, count


def _price_solve(graph: Graph, certificate: Certificate, *, recover_clocks: bool):
    if graph.project_valu_shift != certificate.project_valu_shift:
        raise ValueError("graph and certificate must agree on the VALU shift model")
    integer(certificate.horizon, "horizon", 1)
    integer(certificate.earlier, "earlier shift")
    integer(certificate.later, "later shift")
    supply, curves = price_curves(graph.capacities, certificate)
    groups, lower, upper, demand = collapse(graph, certificate)
    if any(lo > hi for lo, hi in zip(lower, upper, strict=True)):
        result = Result("precedence_infeasible", supply, None, None, len(graph.cycles), len(groups.members), 0, 0, None)
        return result, None
    base, coefficients = threshold_costs(lower, upper, demand, curves)
    negative = (key for key, weight in coefficients.items() if weight < 0)
    positive = (key for key, weight in coefficients.items() if weight > 0)
    maximum, edge_count, source_side = _verified_cut(
        coefficients, projected_implications(groups, lower, upper, negative, positive), recover_clocks=recover_clocks
    )
    minimum = base + sum(min(0, weight) for weight in coefficients.values()) + maximum
    status = "capacity_infeasible" if minimum > supply else "inconclusive"
    result = Result(
        status,
        supply,
        minimum,
        minimum - supply,
        len(graph.cycles),
        len(groups.members),
        len(coefficients),
        edge_count,
        maximum,
    )

    if not recover_clocks:
        return result, None

    # An ideal satisfies the negative coefficients on the source side and
    # avoids the positive coefficients on the sink side. The projected arcs
    # certify that these restrictions extend to every omitted threshold.
    for (job, tick), weight in coefficients.items():
        if weight < 0 and (job, tick) in source_side:
            upper[job] = min(upper[job], tick)
        elif weight > 0 and (job, tick) not in source_side:
            lower[job] = max(lower[job], tick + 1)
    for job in reversed(groups.order):
        for child, lag in groups.succs[job]:
            upper[job] = min(upper[job], upper[child] - lag)

    clocks = [0] * len(groups.members)
    for job in groups.order:
        for pred, lag in groups.preds[job]:
            lower[job] = max(lower[job], clocks[pred] + lag)
        if lower[job] > upper[job]:
            raise RuntimeError("minimum cut does not extend to a feasible priced calendar")
        source = graph.cycles[groups.members[job][0]]
        clocks[job] = max(lower[job], min(source, upper[job]))
    if base + sum(weight for (job, tick), weight in coefficients.items() if clocks[job] <= tick) != minimum:
        raise RuntimeError("recovered clocks do not attain the checked minimum price")
    return result, [clocks[group] for group in groups.group]


def verify(graph: Graph, certificate: Certificate) -> Result:
    return _price_solve(graph, certificate, recover_clocks=False)[0]


def minimum_price_clocks(graph: Graph, certificate: Certificate) -> tuple[Result, list[int] | None]:
    """Recover one integral optimum of the price relaxation, without engine caps."""
    return _price_solve(graph, certificate, recover_clocks=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path, help="compact graph, kernel_lift graph or native tape JSON")
    parser.add_argument("certificate", type=Path, help="integer resource price intervals and retiming limits")
    parser.add_argument(
        "--independent-lanes",
        action="store_true",
        help="relax binary VALU lanes to independent clocks on a physical tape",
    )
    parser.add_argument(
        "--dependency-scope",
        choices=("physical", "renamed", "scratch-dataflow"),
        default="physical",
        help="on a tape, keep all ordering, release scratch reuse, or keep only scratch producer edges",
    )
    args = parser.parse_args()
    try:
        source = args.graph.read_bytes()
        certificate = Certificate.from_json(json.loads(args.certificate.read_text()))
        data = json.loads(source)
        if args.independent_lanes or args.dependency_scope != "physical":
            graph = Graph.from_tape(
                data,
                project_valu_shift=certificate.project_valu_shift,
                independent_lanes=args.independent_lanes,
                dependency_scope=args.dependency_scope,
            )
        else:
            graph = Graph.from_json(data, project_valu_shift=certificate.project_valu_shift)
        result = verify(graph, certificate)
    except (OSError, AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(
        json.dumps(
            asdict(result)
            | {
                "input_sha256": hashlib.sha256(source).hexdigest(),
                "horizon": certificate.horizon,
                "earlier": certificate.earlier,
                "later": certificate.later,
                "project_valu_shift": certificate.project_valu_shift,
                **({"independent_lanes": True} if args.independent_lanes else {}),
                **({"dependency_scope": args.dependency_scope} if args.dependency_scope != "physical" else {}),
            },
            indent=2,
        )
    )
    return 1 if result.status == "inconclusive" else 0


if __name__ == "__main__":
    raise SystemExit(main())
