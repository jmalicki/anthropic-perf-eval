"""Schedule competing record lookup implementations using the same live interfaces as the native ladder."""

from collections import defaultdict
from dataclasses import dataclass, replace

from scripts.research import dispatch_rungs as rung
from solver.control_dispatch.schedule import IssueGraph, ScheduleHint, choose_schedule


@dataclass(frozen=True)
class Issue:
    engine: str | None
    slot: tuple | None
    family_pc: int | None
    reads: frozenset
    writes: frozenset
    demand: tuple


MEMORY = "memory"


def instruction(engine, slot):
    if engine == "store":
        name, address, payload = slot
        if name not in ("store", "vstore"):
            raise ValueError(f"unsupported store {name}")
        words = 8 if name == "vstore" else 1
        reads, writes = [address, *range(payload, payload + words)], [MEMORY]
    else:
        reads, writes = rung.access(engine, slot)
        if engine == "load" and slot[0] != "const":
            reads = [*reads, MEMORY]
    return Issue(engine, tuple(slot), None, frozenset(reads), frozenset(writes), ((engine, 1),))


def family(program, pcs):
    """Keep each original case's simultaneous writes and within-engine order."""
    reads = set()
    writes = demand = None
    for pc in pcs:
        bundle = program.code[pc]
        ops = [instruction(engine, slot) for engine, slots in bundle.items() for slot in slots]
        uses = tuple(sorted((engine, len(slots)) for engine, slots in bundle.items() if slots))
        defs = frozenset().union(*(op.writes for op in ops))
        if writes is not None and (writes != defs or demand != uses):
            raise ValueError("case families must define the same words and use the same engine counts")
        reads.update(*(op.reads for op in ops))
        writes, demand = defs, uses
    if writes is None or demand is None:
        raise ValueError("expected a nonempty case family")
    return Issue(None, None, pcs[0], frozenset(reads), writes, demand)


def dependencies(stages):
    """Preserve physical definitions, including reads of the old value within one tick."""
    issues = []
    edges = {}
    writers = {}
    readers = defaultdict(set)

    def precede(a, b, lag):
        if a != b:
            edges[a, b] = max(lag, edges.get((a, b), lag))

    for stage in stages:
        positions = list(enumerate(stage, start=len(issues)))
        issues.extend(stage)
        new_writers = {}
        for i, op in positions:
            for word in op.reads:
                if word in writers:
                    precede(writers[word], i, 1)
                readers[word].add(i)
            for word in op.writes:
                if word in new_writers:
                    raise ValueError("ambiguous simultaneous definitions")
                new_writers[word] = i
        for word, i in new_writers.items():
            if word in writers:
                precede(writers[word], i, 1)
            for r in readers.pop(word, ()):
                precede(r, i, 0)
        writers.update(new_writers)
    return issues, edges


def graph(issues, edges):
    return IssueGraph(tuple(i.demand for i in issues), tuple((a, b, lag) for (a, b), lag in sorted(edges.items())))


def lookup_tasks(program):
    stages = []
    for pcs in program.stages:
        if len(pcs) > 1:
            stages.append([family(program, pcs)])
        else:
            ordinary = program.code[pcs[0]]
            stages.append([instruction(e, slot) for e, slots in ordinary.items() for slot in slots])
    issues, edges = dependencies(stages)
    chain = [i for i, op in enumerate(issues) if op.family_pc is not None or op.slot[0] == "jump_indirect"]
    for a, b in zip(chain, chain[1:]):
        # A one-bundle case cannot fall through into the next alternative.
        # The first jump and all executed cases occupy consecutive ticks.
        if edges.get((a, b), 0) > 1 or edges.get((b, a), -1) > -1:
            raise ValueError("case shape conflicts with physical dependencies")
        edges[a, b], edges[b, a] = 1, -1
    issue_graph = graph(issues, edges)
    if len(chain) >= 2:
        # The entry instruction is placed in the physical prefix. Its PC
        # must precede the first fixed-address case table.
        origin = issues[chain[1]].family_pc
        if origin is None:
            raise ValueError("expected the entry jump to precede a case family")
        issue_graph = replace(issue_graph, latest=((chain[0], origin - 1),))
    return issues, issue_graph


def background_tasks(counts):
    by_engine = rung.background_ops(*counts)
    # These streams are independent. Original order on each scratch version
    # follows the rung's round-robin construction.
    issues, edges = dependencies([[instruction(e, slot)] for e, slots in by_engine.items() for slot in slots])
    return issues, graph(issues, edges)


def solve_case(
    programs,
    background,
    *,
    budget,
    pricing,
    resource_groups=False,
    prefer_floor=False,
    trace=False,
    start_hint=None,
    export_hint=False,
):
    """Optionally transfer solver coordinates before physical calendar compression."""
    tasks = {}
    graphs = {}
    for name, program in programs.items():
        tasks[name], graphs[name] = lookup_tasks(program)
    common, shared_graph = background_tasks(background)
    shared_reads = {word for op in common for word in op.reads}
    shared_writes = {word for op in common for word in op.writes}
    if any(
        shared_writes.intersection(op.reads | op.writes) or shared_reads.intersection(op.writes)
        for arm in tasks.values()
        for op in arm
    ):
        raise ValueError("background and lookup are not independent")
    # Concatenating the source stages with the shared work always fits.
    horizon = max(len(p.stages) for p in programs.values()) + len(common)
    result = choose_schedule(
        graphs,
        shared_graph,
        rung.CAPS,
        horizon=horizon,
        budget=budget,
        expose_windows=pricing,
        resource_groups=resource_groups,
        prefer_floor=prefer_floor,
        trace=trace,
        start_hint=start_hint,
    )
    if export_hint and result["implementation"] is not None:
        result["solution_hint"] = ScheduleHint.from_result(result)
    selected = result["implementation"]
    shared_times = result.pop("shared_ticks")
    arm_times = result.pop("implementation_ticks")
    if selected is None:
        return result, None
    # All issue separations extracted here are at most one tick. Deleting an
    # unused tick preserves old/new value order, capacities and case adjacency.
    # Empty physical bundles do not advance the simulator cycle counter.
    ticks_used = sorted(set(shared_times).union(arm_times))
    if len(ticks_used) != result["cycles"]:
        if result["status"] == "OPTIMAL" or len(ticks_used) < result["bound"]:
            raise ValueError("dense physical schedule contradicts the reported bound")
        rank = {tick: i for i, tick in enumerate(ticks_used)}
        shared_times = [rank[t] for t in shared_times]
        arm_times = [rank[t] for t in arm_times]
        result["solver_incumbent"] = result["cycles"]
        result["cycles"] = len(ticks_used)
    family_ticks = {}
    fixed = []
    for issues, ticks in ((common, shared_times), (tasks[selected], arm_times)):
        for issue, t in zip(issues, ticks, strict=True):
            if issue.family_pc is None:
                fixed.append((t, issue.engine, issue.slot))
            else:
                family_ticks[issue.family_pc] = t
    return result, (fixed, family_ticks)
