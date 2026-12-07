"""Maximum unit-job assignment to capacitated ports and its choice supports."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from operator import index

from ortools.graph.python import max_flow


@dataclass(frozen=True)
class CapacityMatching:
    """Hall deficiency and individual choices across all maximum matchings."""

    minimum_unmatched: int
    deficient_jobs: tuple[int, ...]
    supported_ports: tuple[frozenset[int], ...]
    can_be_unmatched: tuple[bool, ...]


def capacity_matching(domains: Sequence[Iterable[int]], capacities: Sequence[int]) -> CapacityMatching:
    """Assign as many unit jobs as possible to their allowed zero-based ports.

    Return a Hall cohort attaining the minimum unmatched count, plus each job's
    supported ports and unmatched status over all maximum matchings. Supports
    are individual. Use the cohort's union of original domains for its capacity.
    """
    port_capacities = tuple(map(index, capacities))
    if any(capacity < 0 for capacity in port_capacities):
        raise ValueError("port capacities must be nonnegative")
    job_domains = tuple(sorted(set(map(index, domain))) for domain in domains)
    jobs = len(job_domains)
    ports = len(port_capacities)
    if any(port < 0 or port >= ports for domain in job_domains for port in domain):
        raise ValueError("port index outside capacities")
    if not any(job_domains):
        return CapacityMatching(jobs, tuple(range(jobs)), (frozenset(),) * jobs, (True,) * jobs)

    source = 0
    first_port = jobs + 1
    sink = first_port + ports
    graph = max_flow.SimpleMaxFlow()
    source_arcs = [graph.add_arc_with_capacity(source, job, 1) for job in range(1, jobs + 1)]
    for port, capacity in enumerate(port_capacities, start=first_port):
        graph.add_arc_with_capacity(port, sink, min(capacity, jobs))
    # A minimum cut costs at most `jobs`. A cut that retains a job must retain
    # its entire neighborhood, even when a job-to-port arc carries one unit.
    choices = [
        [(port, graph.add_arc_with_capacity(job, first_port + port, jobs + 1)) for port in domain]
        for job, domain in enumerate(job_domains, start=1)
    ]
    if graph.solve(source, sink) != graph.OPTIMAL:
        raise RuntimeError("capacitated matching did not produce an optimal flow")

    deficient_jobs = tuple(sorted(node - 1 for node in graph.get_source_side_min_cut() if 1 <= node <= jobs))
    component = _residual_components(graph, sink + 1)
    # Maximum flows differ by a circulation. An unused choice can gain a unit
    # along a residual cycle. Leaving a matched job out uses its reverse arc
    # to the source, which must also lie in a residual cycle.
    supported_ports = tuple(
        frozenset(port for port, arc in arcs if graph.flow(arc) or component[job] == component[first_port + port])
        for job, arcs in enumerate(choices, start=1)
    )
    can_be_unmatched = tuple(
        graph.flow(arc) == 0 or component[job] == component[source] for job, arc in enumerate(source_arcs, start=1)
    )
    return CapacityMatching(jobs - graph.optimal_flow(), deficient_jobs, supported_ports, can_be_unmatched)


def _residual_components(graph: max_flow.SimpleMaxFlow, nodes: int) -> list[int]:
    successors: list[list[int]] = [[] for _ in range(nodes)]
    predecessors: list[list[int]] = [[] for _ in range(nodes)]
    for arc in range(graph.num_arcs()):
        tail, head = graph.tail(arc), graph.head(arc)
        flow = graph.flow(arc)
        if flow < graph.capacity(arc):
            successors[tail].append(head)
            predecessors[head].append(tail)
        if flow:
            successors[head].append(tail)
            predecessors[tail].append(head)

    # Kosaraju's two passes use explicit stacks for large alternating chains.
    seen = [False] * nodes
    order = []
    for root in range(nodes):
        if seen[root]:
            continue
        seen[root] = True
        stack = [(root, iter(successors[root]))]
        while stack:
            node, neighbors = stack[-1]
            neighbor = next(neighbors, None)
            if neighbor is None:
                order.append(node)
                stack.pop()
            elif not seen[neighbor]:
                seen[neighbor] = True
                stack.append((neighbor, iter(successors[neighbor])))

    component = [-1] * nodes
    for root in reversed(order):
        if component[root] != -1:
            continue
        component[root] = root
        pending = [root]
        while pending:
            for neighbor in predecessors[pending.pop()]:
                if component[neighbor] == -1:
                    component[neighbor] = root
                    pending.append(neighbor)
    return component
