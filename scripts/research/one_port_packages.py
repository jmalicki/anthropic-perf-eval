"""Exact selection of unit issues with interval windows on one machine port."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from heapq import heappop, heappush
import math

from ortools.sat.python import cp_model


@dataclass(frozen=True)
class Package:
    windows: tuple[tuple[int, int], ...]
    refund: int | None = None

    @property
    def viable(self) -> bool:
        return all(start <= end for start, end in self.windows)


@dataclass
class Selection:
    status: str
    chosen: tuple[int, ...] | None
    calendar: tuple[tuple[int, int, int], ...]
    upper_bound: int | None
    deterministic_time: float | None
    rows: int
    variables: int


class OnePort:
    """Fixed busy ticks, with exclusive ownership of conditional refunds."""

    def __init__(self, horizon: int, busy: set[int], packages: dict[int, Package]):
        if horizon < 1 or any(not 0 <= tick < horizon for tick in busy):
            raise ValueError("busy ticks must be inside a positive horizon")
        refunds = [pkg.refund for pkg in packages.values() if pkg.refund is not None]
        if len(refunds) != len(set(refunds)) or any(tick not in busy for tick in refunds):
            raise ValueError("each refund must own a distinct busy tick")
        if any(
            not (0 <= start <= horizon and -1 <= end < horizon)
            for pkg in packages.values()
            for start, end in pkg.windows
        ):
            raise ValueError("lane windows must be inside the horizon")
        self.horizon = horizon
        self.busy = frozenset(busy)
        self.packages = dict(packages)

    def hall_rows(self):
        """Contained lane demand minus selected refunds must fit the original vacancies."""
        packages = {i: pkg for i, pkg in self.packages.items() if pkg.viable}
        starts = sorted({start for pkg in packages.values() for start, _ in pkg.windows})
        ends = sorted({end for pkg in packages.values() for _, end in pkg.windows})
        spare = [0]
        for tick in range(self.horizon):
            spare.append(spare[-1] + (tick not in self.busy))
        rows = {}
        # An interval witness can be tightened to the earliest release and
        # latest deadline of the jobs it contains. Free ticks can only decrease.
        for start in starts:
            contained_ends = {
                i: sorted(end for release, end in pkg.windows if release >= start) for i, pkg in packages.items()
            }
            for end in ends:
                if end < start:
                    continue
                capacity = spare[end + 1] - spare[start]
                terms = []
                for i, pkg in packages.items():
                    refund = pkg.refund is not None and start <= pkg.refund <= end
                    demand = bisect_right(contained_ends[i], end) - refund
                    if demand:
                        terms.append((i, demand))
                if sum(max(0, demand) for _, demand in terms) > capacity:
                    key = tuple(terms)
                    rows[key] = min(capacity, rows.get(key, capacity))
        return rows

    def assign(self, chosen):
        """Earliest-deadline-first placement, or None if the choices cannot fit."""
        chosen = tuple(chosen)
        if len(set(chosen)) != len(chosen):
            raise ValueError("package selection contains duplicates")
        packages = [self.packages[i] for i in chosen]
        if any(not pkg.viable for pkg in packages):
            return None
        free = (set(range(self.horizon)) - self.busy) | {pkg.refund for pkg in packages if pkg.refund is not None}
        lanes = sorted(
            (start, end, i, lane)
            for i, pkg in zip(chosen, packages, strict=True)
            for lane, (start, end) in enumerate(pkg.windows)
        )
        pending = []
        assigned = []
        index = 0
        for tick in sorted(free):
            while index < len(lanes) and lanes[index][0] <= tick:
                _, end, i, lane = lanes[index]
                heappush(pending, (end, i, lane))
                index += 1
            if pending:
                end, i, lane = heappop(pending)
                if end < tick:
                    return None
                assigned.append((i, lane, tick))
        return tuple(assigned) if index == len(lanes) and not pending else None

    def add_hall_rows(self, model, active):
        """Constrain a caller's package-selection literals without creating lane clocks."""
        for i, pkg in self.packages.items():
            if not pkg.viable:
                model.add(active[i] == 0)
        rows = self.hall_rows()
        for terms, capacity in rows.items():
            model.add(sum(demand * active[i] for i, demand in terms) <= capacity)
        return len(rows)

    def add_time_indexed_rows(self, model, active, warm_calendar):
        """Reference formulation with one literal for each possible lane issue tick."""
        refundable = {pkg.refund: i for i, pkg in self.packages.items() if pkg.refund is not None}
        fixed = self.busy - refundable.keys()
        rows = defaultdict(list)
        for i, pkg in self.packages.items():
            if pkg.refund is not None:
                rows[pkg.refund].append(~active[i])
            for lane, (start, end) in enumerate(pkg.windows):
                placements = []
                for tick in range(start, end + 1):
                    if tick in fixed:
                        continue
                    bit = model.new_bool_var("")
                    model.add_hint(bit, int((i, lane, tick) in warm_calendar))
                    rows[tick].append(bit)
                    placements.append(bit)
                model.add(sum(placements) == active[i])
        for terms in rows.values():
            model.add(sum(terms) <= 1)
        return len(rows)

    def solve(self, deterministic_time, *, formulation="hall", fixed=None, warm=()) -> Selection:
        """Maximize selected packages and keep a validated incumbent if search stops."""
        if not math.isfinite(deterministic_time) or deterministic_time < 0:
            raise ValueError("deterministic budget must be finite and nonnegative")
        if formulation not in ("hall", "time-indexed"):
            raise ValueError("expected hall or time-indexed formulation")
        fixed = {} if fixed is None else fixed
        warm = tuple(warm)
        warm_set = set(warm)
        if set(fixed) - self.packages.keys() or warm_set - self.packages.keys() or len(warm_set) != len(warm):
            raise ValueError("fixed and warm choices must identify existing packages once")
        if any(type(choice) is not bool for choice in fixed.values()):
            raise ValueError("fixed choices must be boolean")
        warm_calendar = self.assign(warm)
        if warm_calendar is None:
            raise ValueError("warm choices do not have a feasible calendar")
        fallback = warm if all((i in warm_set) == enabled for i, enabled in fixed.items()) else None
        if not deterministic_time:
            return Selection(
                "BUDGET_EXHAUSTED", fallback, warm_calendar if fallback is not None else (), None, 0.0, 0, 0
            )

        model = cp_model.CpModel()
        active = {i: model.new_bool_var("") for i in self.packages}
        for i, choice in fixed.items():
            model.add(active[i] == choice)
        if formulation == "hall":
            rows = self.add_hall_rows(model, active)
        else:
            rows = self.add_time_indexed_rows(model, active, set(warm_calendar))
        for i, bit in active.items():
            model.add_hint(bit, int(i in warm_set))
        model.maximize(sum(active.values()))
        variables = len(model.proto.variables)

        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_deterministic_time = deterministic_time
        try:
            status = solver.solve(model)
        except KeyboardInterrupt:
            return Selection(
                "INTERRUPTED", fallback, warm_calendar if fallback is not None else (), None, None, rows, variables
            )
        consumed = solver.response_proto.deterministic_time
        chosen, calendar, bound = fallback, warm_calendar if fallback is not None else (), None
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            chosen = tuple(i for i, bit in active.items() if solver.boolean_value(bit))
            calendar = self.assign(chosen)
            if calendar is None:
                raise ValueError("solver selected packages without a legal one-port calendar")
            if fallback is not None and len(chosen) < len(fallback):
                chosen, calendar = fallback, warm_calendar
            bound = math.floor(solver.best_objective_bound)
        elif status == cp_model.INFEASIBLE:
            if fallback is not None:
                raise ValueError("solver excluded the validated warm calendar")
        return Selection(solver.status_name(status), chosen, calendar, bound, consumed, rows, variables)
