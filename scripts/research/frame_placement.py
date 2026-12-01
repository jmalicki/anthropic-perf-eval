"""CP-SAT placement for frame-repair operations and equivalent word sources.

The caller supplies a proved donor calendar and exact representation windows.
A scheduled solution is an input to the donor-specific effect verifier.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations

from ortools.sat.python import cp_model


@dataclass(frozen=True)
class Encoding:
    """One physical instruction, or an equivalent choice of encoding."""
    engine: str
    slot: tuple
    earliest: int
    latest: int
    scratch_writes: frozenset = frozenset()
    memory_writes: frozenset = frozenset()
    demand: int = 1
    scratch_reads: frozenset = frozenset()
    memory_reads: frozenset = frozenset()


@dataclass(frozen=True)
class Edge:
    prior: str
    later: str
    lag: int = 1


@dataclass
class FrameCalendar:
    """All epoch indices are execution times, independent of physical PC."""
    capacities: dict
    occupied: list
    donor_live_after: list = field(default_factory=list)
    donor_scratch_writes: list = field(default_factory=list)
    donor_last_memory_touch: dict = field(default_factory=dict)

    def accepts(self, tick, option):
        if 0 <= tick < len(self.occupied):
            if option.demand + self.occupied[tick].get(option.engine, 0) > self.capacities[option.engine]:
                return False
        if 0 <= tick < len(self.donor_live_after):
            if option.scratch_writes & (self.donor_live_after[tick] | self.donor_scratch_writes[tick]):
                return False
        return all(tick > self.donor_last_memory_touch.get(word, -10**9)
                   for word in option.memory_writes)


@dataclass(frozen=True)
class Resident:
    """A produced encoding retained in scratch or memory until its consumer."""
    producer: str
    consumer: str
    scratch: frozenset = frozenset()
    memory: frozenset = frozenset()
    donor_clobbers: tuple = ()


def place(calendar, alternatives, edges, lower, upper, *, residents=(), seconds=5,
          minimize=False, hints=None):
    """Place one instruction encoding for every required operation.

    Committed data requires a lag of one. A WAR edge can permit both
    operations to issue together because this ISA reads before commit.
    Bounds are inclusive. Negative ticks represent added entry bundles.
    """
    if not alternatives:
        return "OPTIMAL", {}
    model = cp_model.CpModel()
    times, selected = {}, {}
    slots = defaultdict(list)
    accesses = defaultdict(list)
    for name, options in alternatives.items():
        time = model.new_int_var(lower, upper, name)
        times[name] = time
        variants = []
        for serial, option in enumerate(options):
            ticks = [tick for tick in range(max(lower, option.earliest), min(upper, option.latest)+1)
                     if calendar.accepts(tick, option)]
            if not ticks:
                continue
            chosen = model.new_bool_var(f"{name}_encoding_{serial}")
            model.add_linear_expression_in_domain(
                time, cp_model.Domain.from_values(ticks)).only_enforce_if(chosen)
            variants.append((chosen, option))
            interval = model.new_optional_fixed_size_interval_var(
                time, 1, chosen, f"{name}_event_{serial}")
            slots[option.engine].append((interval, option.demand))
            for scratch_word in option.scratch_writes:
                accesses["scratch", scratch_word].append((name, chosen))
            for mem_word in option.memory_writes:
                accesses["memory", mem_word].append((name, chosen))
        if not variants:
            return "INFEASIBLE", {}
        model.add_exactly_one(chosen for chosen, _ in variants)
        selected[name] = variants
        if hints and name in hints and lower <= hints[name] <= upper:
            model.add_hint(time, hints[name])
    for edge in edges:
        model.add(times[edge.later] >= times[edge.prior] + edge.lag)
    for variants in accesses.values():
        for (left,l_on),(right,r_on) in combinations(variants,2):
            if left != right:
                model.add(times[left] != times[right]).only_enforce_if(l_on,r_on)
    for residence in residents:
        created = times[residence.producer]
        used = times[residence.consumer]
        model.add(used > created)
        for tick in residence.donor_clobbers:
            before = model.new_bool_var(f"residence_boundary_{residence.producer}_{tick}")
            model.add(used <= tick).only_enforce_if(before)
            model.add(created > tick).only_enforce_if(~before)
        for name,variants in selected.items():
            if name == residence.producer:
                continue
            for chosen,option in variants:
                if not (residence.scratch & option.scratch_writes or
                        residence.memory & option.memory_writes):
                    continue
                precedes = model.new_bool_var(f"residence_clobber_{residence.producer}_{name}")
                model.add(times[name] < created).only_enforce_if(chosen,precedes)
                model.add(times[name] >= used).only_enforce_if(chosen,~precedes)
    for engine, intervals in slots.items():
        if upper >= 0:
            for tick in range(max(lower, 0), min(upper+1, len(calendar.occupied))):
                demand = calendar.occupied[tick].get(engine, 0)
                if demand:
                    unit = model.new_fixed_size_interval_var(tick, 1, f"native_{engine}_{tick}")
                    intervals.append((unit, demand))
        model.add_cumulative([v for v,_ in intervals], [d for _,d in intervals],
                             calendar.capacities[engine])
    if minimize:
        end = model.new_int_var(lower, upper, "end")
        model.add_max_equality(end, list(times.values()))
        model.minimize(end)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    state = solver.solve(model)
    if state not in (cp_model.OPTIMAL,cp_model.FEASIBLE):
        return solver.status_name(state), {}
    answer = {name:(solver.value(times[name]),next(opt for lit,opt in selected[name] if solver.value(lit)))
              for name in times}
    return solver.status_name(state),answer


@dataclass(frozen=True)
class Capture:
    """A raw or constant-XOR representation available in one of several epochs.

    words maps protected original addresses to (physical lane, XOR mask).
    Payload semantics come from a validated provenance analysis.
    """
    name: str
    words: dict
    times: tuple
    engine: str | None
    cost: int = 1


def cover(required, captures, vacancies, *, seconds=5):
    """Select captures by original-word coverage and coissue capacity.

    A capture can provide several words. Different selected captures may carry
    equivalent versions of a word. A resident input has no issue engine.
    """
    model = cp_model.CpModel()
    used, providers, engine_ticks = {}, defaultdict(list), defaultdict(list)
    choices = {}
    required = set(required)
    for capture in captures:
        if not (required & capture.words.keys()):
            continue
        tag = model.new_bool_var(capture.name)
        used[capture.name] = tag
        options = {}
        if capture.engine is not None:
            for tick in capture.times:
                if vacancies.get((capture.engine,tick), 0):
                    lit = model.new_bool_var(f"{capture.name}_{tick}")
                    options[tick] = lit
                    engine_ticks[capture.engine,tick].append(lit)
            model.add(sum(options.values()) == tag)
        choices[capture.name] = options
        for word in required & capture.words.keys():
            providers[word].append(tag)
    for word in required:
        if not providers[word]:
            return "INFEASIBLE", {}
        model.add_bool_or(providers[word])
    for key,slots in engine_ticks.items():
        model.add(sum(slots) <= vacancies[key])
    all_costs = {c.name:c.cost for c in captures}
    model.minimize(sum(all_costs[name]*on for name,on in used.items()))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL,cp_model.FEASIBLE):
        return solver.status_name(status), {}
    return solver.status_name(status), {
        name:next((tick for tick,lit in choices[name].items() if solver.value(lit)),None)
        for name,on in used.items() if solver.value(on)
    }
