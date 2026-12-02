"""Fit wrapper arithmetic into a fixed donor calendar."""

from collections import Counter, defaultdict

from ortools.sat.python import cp_model

from scripts.research.frozen_region import straight_line_slot_effects
from scripts.research import public_880_frame as frame


ARITHMETIC_ENGINES = frozenset({"alu", "valu", "flow"})


class _InfeasibleRepair(ValueError):
    pass


def _conflicts(schedule):
    for tick, native, bundle in frame.calendar(schedule):
        for engine, slots in bundle.items():
            outside = len(schedule.donor[tick].get(engine, ())) if native else 0
            if len(slots) + outside > frame.machine.SLOT_LIMITS[engine]:
                yield tick, native, engine, len(slots) + outside


def retime_arithmetic(schedule, seconds=10):
    """Change only wrapper arithmetic clocks, preserving scratch version order.

    Native cycles and all wrapper memory issues remain fixed. Intervals are
    constrained by pre-commit RAW/WAR/WAW edges across both parts of the tape.
    The caller verifies memory provenance again after this scheduling pass.
    """
    conflicts = list(_conflicts(schedule))
    if not conflicts:
        return []
    engines = {engine for _, _, engine, _ in conflicts}
    if not engines <= ARITHMETIC_ENGINES or any(not native for _, native, _, _ in conflicts):
        raise ValueError(f"frame has unsupported issue conflicts {conflicts}")

    try:
        return _retime_arithmetic(schedule, engines, seconds)
    except _InfeasibleRepair:
        if engines == ARITHMETIC_ENGINES:
            raise
        return _retime_arithmetic(schedule, ARITHMETIC_ENGINES, seconds)


def _retime_arithmetic(schedule, engines, seconds):
    model = cp_model.CpModel()
    fixed = Counter()
    operations = []
    last_writer = {}
    pending_readers = defaultdict(set)
    movable = {}
    ticks = {}
    edges = set()

    for clock, (tick, native, bundle) in enumerate(frame.calendar(schedule)):
        if native:
            ticks[clock] = tick
        native_bundle = schedule.donor[tick] if native else {}
        pending = {}
        for wrapper, source in ((False, native_bundle), (True, bundle)):
            for engine, slots in source.items():
                for position, slot in enumerate(slots):
                    ref = clock, engine, wrapper, position
                    written, read = straight_line_slot_effects(engine, slot)
                    for base, width in read:
                        for word in frame.words(base, width):
                            if word in last_writer:
                                edges.add((last_writer[word], ref, 1))
                            pending_readers[word].add(ref)
                    for base, width in written:
                        for word in frame.words(base, width):
                            if word in pending:
                                raise ValueError(f"simultaneous logical scratch writers at {clock}")
                            pending[word] = ref
                    if wrapper and native and engine in engines:
                        operations.append((ref, slot))
                    elif engine in engines:
                        fixed[clock, engine] += 1
        for word, writer in pending.items():
            if word in last_writer:
                edges.add((last_writer[word], writer, 1))
            edges.update((reader, writer, 0) for reader in pending_readers.pop(word, ()) if reader != writer)
            last_writer[word] = writer

    intervals, demands = defaultdict(list), defaultdict(list)
    for ref, _ in operations:
        clock, engine, _, _ = ref
        # Keep the workload on its side of the original frame insertion.
        before_insertion = clock < frame.INSERT_BEFORE
        allowed = [
            c
            for c in ticks
            if (c < frame.INSERT_BEFORE) == before_insertion and fixed[c, engine] < frame.machine.SLOT_LIMITS[engine]
        ]
        if not allowed:
            raise _InfeasibleRepair(f"no free frame arithmetic issue for {ref}")
        issue = model.new_int_var_from_domain(cp_model.Domain.from_values(allowed), str(ref))
        movable[ref] = issue
        intervals[engine].append(model.new_fixed_size_interval_var(issue, 1, str(ref)))
        demands[engine].append(1)
    for (clock, engine), count in fixed.items():
        if count:
            intervals[engine].append(model.new_fixed_size_interval_var(clock, 1, str((clock, engine))))
            demands[engine].append(count)
    for engine in sorted(engines):
        model.add_cumulative(intervals[engine], demands[engine], frame.machine.SLOT_LIMITS[engine])
    for source, dest, gap in sorted(edges):
        if source in movable or dest in movable:
            model.add(movable.get(dest, dest[0]) >= movable.get(source, source[0]) + gap)

    costs = []
    for ref, variable in movable.items():
        shift = model.new_int_var(0, len(schedule.donor), f"shift/{ref}")
        model.add_abs_equality(shift, variable - ref[0])
        costs.append(shift)
    model.minimize(sum(costs))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(model)
    if status == cp_model.INFEASIBLE:
        raise _InfeasibleRepair("cannot fit frame arithmetic into fixed calendar: INFEASIBLE")
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise ValueError(f"cannot fit frame arithmetic into fixed calendar: {solver.status_name(status)}")

    for bundle in schedule.added:
        for engine in engines:
            bundle.pop(engine, None)
    moves = []
    for ref, slot in operations:
        source, engine, _, _ = ref
        target = solver.value(movable[ref])
        frame.issue(schedule.added[ticks[target]], engine, *slot)
        if target != source:
            moves.append(
                {
                    "engine": engine,
                    "opcode": slot[0],
                    "source_donor_cycle": ticks[source],
                    "target_donor_cycle": ticks[target],
                }
            )
    if remaining := list(_conflicts(schedule)):
        raise ValueError(f"frame scheduling left issue conflicts {remaining}")
    return moves
