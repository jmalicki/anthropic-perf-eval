"""Project threshold implications through a fixed, condensed retiming DAG."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from heapq import heappop, heappush

from scripts.kernel_lift import Condensed

Threshold = tuple[int, int]  # (group ID, inclusive issue cutoff)


def projected_implications(
    groups: Condensed,
    lower: Sequence[int],
    upper: Sequence[int],
    sources: Iterable[Threshold],
    interest: Iterable[Threshold],
) -> Iterator[tuple[Threshold, Threshold]]:
    """Yield source/interest pairs implied by monotone thresholds and precedence lags.

    A threshold (j, t) is the event that job j issues at or before t. The
    domains must be nonempty and closed under the minimum lags. Supplied
    thresholds must vary over their domains. Self-implications are omitted.
    """
    n = len(groups.preds)
    if len(lower) != n or len(upper) != n:
        raise ValueError("threshold bounds must cover every group")
    order = {job: pos for pos, job in enumerate(groups.order)}

    def validate(job, cutoff):
        if not 0 <= job < n or not lower[job] <= cutoff < upper[job]:
            raise ValueError(f"threshold {(job, cutoff)} must vary over its group domain")

    support = defaultdict(list)
    for job, cutoff in sorted(set(interest)):
        validate(job, cutoff)
        support[job].append(cutoff)
    for source in sorted(set(sources)):
        node, cutoff = source
        validate(node, cutoff)
        tight = {node: cutoff}
        pending = [(-order[node], node)]
        while pending:
            _, job = heappop(pending)
            bound = tight[job]
            for pred, lag in groups.preds[job]:
                earlier = bound - lag
                if earlier < tight.get(pred, upper[pred]):
                    if earlier < lower[pred]:
                        raise ValueError("projection reached a threshold outside the closed domains")
                    if pred not in tight:
                        heappush(pending, (-order[pred], pred))
                    tight[pred] = earlier
        for job in sorted(tight.keys() & support.keys()):
            cutoffs = support[job]
            for i in range(bisect_left(cutoffs, tight[job]), len(cutoffs)):
                target = job, cutoffs[i]
                if target != source:
                    yield source, target
