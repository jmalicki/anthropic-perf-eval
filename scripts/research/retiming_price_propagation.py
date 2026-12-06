"""Determine issue-time bounds by refuting conditional integer price cuts."""

from __future__ import annotations

from dataclasses import dataclass

from scripts.research.retiming_price_certificate import (
    Certificate,
    Graph,
    Result,
    collapse,
    integer,
    price_curves,
    threshold_costs,
)
from scripts.research.retiming_price_flow import PriceFlow
from scripts.research.retiming_thresholds import projected_implications


@dataclass(frozen=True)
class Cutoff:
    operations: tuple[int, ...]
    tick: int
    at_or_before: bool
    opposing_priced_work: int


@dataclass(frozen=True)
class Propagation:
    result: Result
    cutoff_tests: int
    proved_cutoffs: tuple[Cutoff, ...]


def propagate(graph: Graph, certificate: Certificate, max_checks: int) -> Propagation:
    """Prove the cheaper calendar's cutoff truth values needed by any feasible calendar."""
    if graph.project_valu_shift != certificate.project_valu_shift:
        raise ValueError("graph and certificate must agree on the VALU shift model")
    integer(certificate.horizon, "horizon", 1)
    integer(certificate.earlier, "earlier shift")
    integer(certificate.later, "later shift")
    integer(max_checks, "maximum cutoff checks")
    supply, curves = price_curves(graph.capacities, certificate)
    groups, lower, upper, demand = collapse(graph, certificate)
    if any(lo > hi for lo, hi in zip(lower, upper, strict=True)):
        result = Result("precedence_infeasible", supply, None, None, len(graph.cycles), len(groups.members), 0, 0, None)
        return Propagation(result, 0, ())
    base, coefficients = threshold_costs(lower, upper, demand, curves)
    # Larger price changes are often more informative under a small probe
    # budget. The secondary sort makes the tested menu reproducible.
    order = sorted(coefficients, key=lambda key: (-abs(coefficients[key]), key))[:max_checks]
    probe = set(order)
    # A probe can be a source or target regardless of its price sign.
    # An unprobed event only needs its original negative-source or
    # positive-target role. Projection retains paths through other events.
    sources = probe | {key for key, weight in coefficients.items() if weight < 0}
    targets = probe | {key for key, weight in coefficients.items() if weight > 0}
    edges = projected_implications(groups, lower, upper, sources, targets)
    network = PriceFlow(coefficients, edges, probe=probe)
    network.solve()
    maximum, source_side = network.checked_solution()
    offset = base + sum(min(0, weight) for weight in coefficients.values())
    minimum = offset + maximum
    status = "capacity_infeasible" if minimum > supply else "inconclusive"
    result = Result(
        status,
        supply,
        minimum,
        minimum - supply,
        len(graph.cycles),
        len(groups.members),
        len(coefficients),
        network.implications,
        maximum,
    )
    if status == "capacity_infeasible":
        return Propagation(result, 0, ())

    proofs = []
    for event in order:
        side = event in source_side
        if (value := network.contradicts(event, not side, supply - offset)) is not None:
            group, tick = event
            proofs.append(Cutoff(tuple(groups.members[group]), tick, side, value + offset))
    return Propagation(result, len(order), tuple(proofs))
