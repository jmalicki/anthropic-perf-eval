"""Screen the single-FMA alternatives with source lags and independent Hall windows."""

from collections import Counter, defaultdict, deque
from hashlib import sha256
import json

from ortools.sat import cp_model_pb2

from choice_groups import choice_groups
from choice_lags import add_choice_lags
from constant_arm import HORIZON, resource_bounds
from endpoint import close_bounds, require, signed_precedences
from fma_arm import build_fma
from global_service import geometry
from prefix import CAPACITY, task_list
from scripts.research.cpsat_schedule_crossover import enabled


def propagate(bounds, changes, ordinary, conditional):
    """Apply only changed signed bounds and their effects in the selected graph."""
    n = len(bounds) // 2
    pending = deque()
    queued = set()

    def raise_bound(target, value):
        if value <= bounds[target]:
            return
        opposite = (target + n) % (2 * n)
        require(value <= -bounds[opposite], "empty signed window")
        bounds[target] = value
        if target not in queued:
            pending.append(target)
            queued.add(target)

    for target, value in changes.items():
        raise_bound(target, value)
    while pending:
        origin = pending.popleft()
        queued.remove(origin)
        for group in (ordinary.get(origin, ()), conditional.get(origin, ())):
            for target, lag in group:
                raise_bound(target, bounds[origin] + lag)


def fixed_point(base, jobs, optional_clocks, window, ordinary, conditional):
    bounds = base.copy()
    n = len(bounds) // 2
    seeds = {}
    for origin, edges in conditional.items():
        for target, lag in edges:
            seeds[target] = max(seeds.get(target, bounds[target]), bounds[origin] + lag)
    propagate(bounds, seeds, ordinary, conditional)
    for iteration in range(32):
        # Clip only the Hall windows of the two optional VALUs. This keeps
        # the screen faithful to the independent-engine projection.
        clipped = bounds.copy()
        for i in optional_clocks:
            clipped[i] = max(clipped[i], window[0])
            clipped[n + i] = max(clipped[n + i], -window[1])
        changes = resource_bounds(clipped, jobs, n)
        if not changes:
            return iteration
        propagate(bounds, changes, ordinary, conditional)
    raise RuntimeError("FMA Hall bounds did not stabilize")


def screen_fmas(raw: bytes, donor905: list[int]) -> dict:
    """Return the screened FMA/producer pairs without calling a solver."""
    frame, census = build_fma(raw, donor905)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    _, _, optional, _, _ = geometry(raw)
    first, last = 4, HORIZON - 4
    require(
        all(release >= first and HORIZON - tail <= last for release, tail in optional.values()),
        "optional VALU can issue outside the source middle window",
    )

    tasks = task_list(source)
    vector_clocks = {g: clock for e, clock, g in tasks if e == "cumul_valu" and g in optional}
    require(vector_clocks.keys() == optional.keys(), "optional VALU clocks do not match the source proof")
    producers = {
        fma: producer
        for producer, consumers in choice_groups(source, dict.fromkeys(optional, 1)).items()
        for fma in consumers
    }
    mutable = {i for i, v in enumerate(frame.variables) if list(v.domain) == [0, 1]}
    aliases = mutable - optional.keys()
    require(len(producers) == len(aliases) == census["fma_choices"], "wrong mutable FMA population")
    boolean = {i for i, variable in enumerate(source.variables) if list(variable.domain) == [0, 1]}
    # Use donor domains for guard truth only. The signed projection keeps
    # original numeric clock domains, as the recorded screen did.
    lags = cp_model_pb2.CpModelProto.FromString(raw)
    lags.constraints.extend(frame.constraints[len(source.constraints) :])
    add_choice_lags(lags, boolean)
    _, direct, ordinary, guarded = signed_precedences(lags)
    fma_aliases = {}
    for fma in producers:
        candidates = {i for i, lag in ordinary[fma] if lag == 0 and i in aliases and (fma, 0) in ordinary[i]}
        require(len(candidates) == 1, "expected one source FMA alias")
        (fma_aliases[fma],) = candidates
    require(set(fma_aliases.values()) == aliases, "source aliases must be one-to-one")

    donor_modes = [v.domain[0] for v in frame.variables]
    affected = []
    common = []
    for engine, clock, guard in tasks:
        if guard is not None and max(guard, ~guard) in mutable:
            affected.append((engine, clock, guard))
        elif guard is None or enabled([guard], donor_modes):
            common.append((engine, clock))

    by_literal = defaultdict(list)
    for target, arms in guarded.items():
        for guard, terms in arms.items():
            if max(guard, ~guard) in mutable:
                by_literal[guard].extend((origin, target, lag) for origin, lag in terms)
            elif enabled([guard], donor_modes):
                ordinary[target].update(terms)
    bounds = close_bounds(direct, ordinary, {})
    outgoing = defaultdict(list)
    for target, terms in ordinary.items():
        for origin, lag in terms:
            outgoing[origin].append((target, lag))

    n = len(frame.variables)
    suffix = {
        row.linear.vars[0]: row.linear.domain[0]
        for row in frame.constraints[len(source.constraints) :]
        if row.name == "suffix"
    }
    occupied = Counter(suffix[clock] for engine, clock in common if engine == "cumul_valu" and clock in suffix)
    free_ticks = [tick for tick in range(first, last + 1) if occupied[tick] < CAPACITY["cumul_valu"]]
    supports = {
        g
        for g, clock in vector_clocks.items()
        if any(bounds[clock] <= tick <= -bounds[n + clock] for tick in free_ticks)
    }
    screened = sorted((fma, producer) for fma, producer in producers.items() if {fma, producer} <= supports)
    survivors, exclusions, iterations = [], Counter(), Counter()
    for fma, producer in screened:
        selected = {fma, producer, fma_aliases[fma]}
        conditional = defaultdict(list)
        for bit in mutable:
            for origin, target, lag in by_literal[bit if bit in selected else ~bit]:
                conditional[origin].append((target, lag))
        jobs = [*common, *((e, i) for e, i, g in affected if (max(g, ~g) in selected) == (g >= 0))]
        try:
            rounds = fixed_point(
                bounds, jobs, (vector_clocks[fma], vector_clocks[producer]), (first, last), outgoing, conditional
            )
        except ValueError as error:
            if str(error) not in {"empty signed window", "empty job window", "overloaded Hall interval"}:
                raise
            exclusions[str(error)] += 1
        else:
            survivors.append((fma, producer))
            iterations[rounds] += 1

    pairs = [list(pair) for pair in survivors]
    return {
        "query_sha256": census["query_sha256"],
        "optional_valu_window": [first, last],
        "fma_alternatives": len(producers),
        "nonempty_individual_support": len(screened),
        "hall_survivors": len(survivors),
        "hall_exclusions": dict(exclusions),
        "hall_propagation_rounds": {str(k): v for k, v in sorted(iterations.items())},
        "surviving_fma_producer_pairs": pairs,
        "surviving_pairs_sha256": sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest(),
    }
