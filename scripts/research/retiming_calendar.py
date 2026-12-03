"""Inclusive-cut precedence and pooled issue capacity for fixed-tape retiming."""

from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from heapq import heappop, heappush

from scripts.kernel_lift import Condensed
from scripts.research.retiming_price_certificate import Certificate, Graph, collapse, integer
from scripts.research.retiming_thresholds import Threshold


def interval_ends(horizon: int, head: int, tail: int, interior_width: int | None = None) -> list[int]:
    """Inclusive bucket ends, with unit buckets at the endpoints."""
    integer(horizon, "horizon", 1)
    start = min(integer(head, "first endpoint count"), horizon)
    stop = max(start, horizon - integer(tail, "last endpoint count"))
    if interior_width is not None:
        integer(interior_width, "interior width", 1)
    ends = list(range(start))
    if start < stop:
        if interior_width is not None:
            ends.extend(range(start + interior_width - 1, stop - 1, interior_width))
        ends.append(stop - 1)
    ends.extend(range(stop, horizon))
    return ends


@dataclass(frozen=True)
class CapacityRow:
    bucket: int
    resource: str
    start: int
    stop: int
    terms: list[tuple[Threshold, int]]
    available: int


@dataclass
class BucketCalendar:
    groups: Condensed
    ends: list[int]
    lower: list[int]
    upper: list[int]
    cuts_by_group: list[list[int]]
    thresholds: list[Threshold]
    empty_domains: list[int]
    capacities: list[CapacityRow]
    scope: Certificate

    def implications(self) -> Iterator[tuple[Threshold, Threshold]]:
        if self.empty_domains:
            return
        position = {job: i for i, job in enumerate(self.groups.order)}
        for source_job, source_cuts in enumerate(self.cuts_by_group):
            for earlier, later in zip(source_cuts, source_cuts[1:]):
                yield (source_job, earlier), (source_job, later)
            for cutoff in source_cuts:
                source = source_job, cutoff
                latest = {source_job: cutoff}
                pending = [(-position[source_job], source_job)]
                while pending:
                    _, job = heappop(pending)
                    required = latest[job]
                    if job != source_job:
                        cuts = self.cuts_by_group[job]
                        i = bisect_left(cuts, required)
                        if i < len(cuts):
                            yield source, (job, cuts[i])
                            # This threshold's own implications cover the rest
                            # of the path only when it preserves the exact lag.
                            if cuts[i] == required:
                                continue
                    for pred, lag in self.groups.preds[job]:
                        bound = required - lag
                        if bound < latest.get(pred, self.upper[pred]):
                            if pred not in latest:
                                heappush(pending, (-position[pred], pred))
                            latest[pred] = bound


def build_bucket_calendar(
    graph: Graph, horizon: int, cuts: Iterable[int], *, advance: int | None = None, delay: int | None = None
) -> BucketCalendar:
    """Build the mathematical rows before choosing a solver backend."""
    integer(horizon, "horizon", 1)
    for name, value in (("advance", advance), ("delay", delay)):
        if value is not None:
            integer(value, name)
    ends = sorted({integer(t, "inclusive cut") for t in cuts} | {horizon - 1})
    if ends[-1] != horizon - 1:
        raise ValueError("inclusive cuts must be below the horizon")

    # Missing limits allow the whole horizon, irrespective of the source tick.
    earlier = max(graph.cycles) if advance is None else advance
    later = horizon - 1 if delay is None else delay
    scope = Certificate(horizon, earlier, later, (), project_valu_shift=graph.project_valu_shift)
    groups, lower, upper, demand = collapse(graph, scope)
    empty = [j for j, (lo, hi) in enumerate(zip(lower, upper, strict=True)) if lo > hi]
    if empty:
        return BucketCalendar(groups, ends, lower, upper, [], [], empty, [], scope)

    cuts_by_group = [ends[bisect_left(ends, lo) : bisect_left(ends, hi)] for lo, hi in zip(lower, upper, strict=True)]
    thresholds = [(job, cut) for job, group_cuts in enumerate(cuts_by_group) for cut in group_cuts]
    fixed: Counter[tuple[int, str]] = Counter()
    terms: dict[tuple[int, str], list[tuple[Threshold, int]]] = defaultdict(list)
    for job, resources in enumerate(demand):
        first = bisect_left(ends, lower[job])
        last = bisect_left(ends, upper[job])
        previous = None
        for bucket in range(first, last + 1):
            current = (job, ends[bucket]) if bucket != last else None
            for engine, count in resources.items():
                key = bucket, engine
                if current is None:
                    fixed[key] += count
                else:
                    terms[key].append((current, count))
                if previous is not None:
                    terms[key].append((previous, -count))
            previous = current

    capacities = []
    start = 0
    for bucket, end in enumerate(ends):
        stop = end + 1
        for engine, capacity in sorted(graph.capacities.items()):
            key = bucket, engine
            available = (stop - start) * capacity - fixed[key]
            row = terms[key]
            if sum(max(0, coefficient) for _, coefficient in row) > available:
                capacities.append(CapacityRow(bucket, engine, start, stop, row, available))
        start = stop
    return BucketCalendar(groups, ends, lower, upper, cuts_by_group, thresholds, [], capacities, scope)
