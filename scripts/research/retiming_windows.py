"""Checkable mandatory engine windows for a physical retiming graph."""

import collections

from scripts.kernel_lift import CAP, asap, condense, heights
from scripts.research.issue_capacity_windows import _overload, saturated_windows


def mandatory_window_floor(g, groups, heads, tails, shiftable, flexible_alu, *, lower, horizon, propagate=False):
    """Find a two-sided issue witness below the first passing horizon.

    Include only operations that use their stated physical engine in every
    encoding. Treat co-issued jobs independently in the resource checks.
    For makespan H, the initial issue windows are [head[i], H - tail[i]].
    """
    mandatory = collections.defaultdict(list)
    for i, op in enumerate(g.ops):
        if i not in shiftable and i not in flexible_alu:
            mandatory[op.engine].append(i)

    def prove(target, tighten):
        lows = heads
        highs = [target - tail for tail in tails]
        rounds = []
        while True:
            domains = {engine: [(lows[i], highs[i], i) for i in members] for engine, members in mandatory.items()}
            for engine, jobs in domains.items():
                cap = CAP[engine]
                overload = _overload(jobs, cap)
                if overload is not None:
                    first, last, positions = overload
                    return dict(
                        bound=target + 1,
                        target=target,
                        engine=engine,
                        first_tick=first,
                        last_tick=last,
                        capacity=cap,
                        available_slots=cap * (last - first + 1),
                        required_issues=len(positions),
                        operations=[dict(index=i, head=lows[i], tail=target - highs[i]) for i in positions],
                        **({"propagation": rounds} if rounds else {}),
                    )
            if not tighten:
                return None

            cuts = []
            witnesses = []
            for engine, jobs in domains.items():
                movable_jobs = [(head, latest, i) for head, latest, i in jobs if head < latest]
                if not movable_jobs:
                    continue
                # Fixed jobs still consume slots and can saturate a window.
                for first, last in saturated_windows(jobs, CAP[engine]):
                    window_cuts = []
                    for head, latest, i in movable_jobs:
                        if first <= head <= last < latest:
                            window_cuts.append(dict(operations=[i], tick=last, at_or_before=False))
                        elif head < first <= latest <= last:
                            window_cuts.append(dict(operations=[i], tick=first - 1, at_or_before=True))
                    if window_cuts:
                        cuts.extend(window_cuts)
                        witnesses.append(
                            dict(
                                engine=engine,
                                first_tick=first,
                                last_tick=last,
                                members=[i for head, latest, i in jobs if first <= head <= latest <= last],
                                cutoffs=window_cuts,
                            )
                        )
            if not cuts:
                return None
            rounds.append(witnesses)
            lows, highs = price_issue_domains(groups, lows, highs, cuts)
            for i, (lo, hi) in enumerate(zip(lows, highs, strict=True)):
                if lo > hi:
                    return dict(
                        bound=target + 1,
                        target=target,
                        empty_operation=i,
                        earliest=lo,
                        latest=hi,
                        propagation=rounds,
                    )

    witness = None
    lower = max(lower, max((head + tail for head, tail in zip(heads, tails, strict=True)), default=0))
    limit = horizon + 1
    while lower < limit:
        target = (lower + limit) // 2
        conflict = prove(target, False)
        if conflict is None:
            limit = target
        else:
            lower = target + 1
            witness = conflict
    if propagate:
        # Only scan for tight windows once the cheaper EDF proof stops.
        while lower <= horizon and (conflict := prove(lower, True)) is not None:
            lower += 1
            witness = conflict
    return witness


def _require_integer_fields(row, *fields):
    for field in fields:
        if type(row[field]) is not int:
            raise ValueError(f"invalid window proof: {field} must be an integer")


def verify_mandatory_window_proof(g, proof, *, shiftable=(), flexible_alu=()):
    """Verify a bound using the graph and the model's encoding exclusions."""
    _require_integer_fields(proof, "target", "bound")
    target = proof["target"]
    if target < 0 or proof["bound"] != target + 1:
        raise ValueError("invalid window bound")
    groups = condense(g)
    lows = asap(g, groups)
    highs = [target - tail for tail in heights(g, groups)]
    excluded = set(shiftable) | set(flexible_alu)

    def window(row, members, saturated):
        _require_integer_fields(row, "first_tick", "last_tick")
        engine = row["engine"]
        first, last = row["first_tick"], row["last_tick"]
        capacity = CAP[engine] * (last - first + 1)
        if not 0 <= first <= last < target or len(set(members)) != len(members):
            raise ValueError("invalid window endpoints or duplicate member")
        if any(
            not (
                0 <= i < g.n
                and i not in excluded
                and g.ops[i].engine == engine
                and first <= lows[i] <= highs[i] <= last
            )
            for i in members
        ):
            raise ValueError("window contains an unsupported operation")
        if saturated and len(members) != capacity:
            raise ValueError("window is not saturated")
        if not saturated and not (
            len(members) > capacity
            and len(members) == row["required_issues"]
            and capacity == row["available_slots"]
            and CAP[engine] == row["capacity"]
        ):
            raise ValueError("window does not exceed capacity")
        return engine, first, last

    for round_ in proof.get("propagation", ()):
        cuts = []
        for row in round_:
            members = set(row["members"])
            engine, first, last = window(row, row["members"], True)
            for cut in row["cutoffs"]:
                _require_integer_fields(cut, "tick")
                (i,) = cut["operations"]
                if not (0 <= i < g.n and i not in excluded and i not in members and g.ops[i].engine == engine):
                    raise ValueError("cutoff does not apply to an external mandatory operation")
                if cut["at_or_before"]:
                    valid = cut["tick"] == first - 1 and lows[i] < first <= highs[i] <= last
                else:
                    valid = cut["tick"] == last and first <= lows[i] <= last < highs[i]
                if not valid:
                    raise ValueError("cutoff does not follow from the saturated window")
                cuts.append(cut)
        lows, highs = price_issue_domains(groups, lows, highs, cuts)
    if "empty_operation" in proof:
        _require_integer_fields(proof, "earliest", "latest")
        i = proof["empty_operation"]
        if not (0 <= i < g.n and lows[i] == proof["earliest"] > proof["latest"] == highs[i]):
            raise ValueError("operation still has a legal issue tick")
    else:
        members = [item["index"] for item in proof["operations"]]
        window(proof, members, False)
        for item in proof["operations"]:
            _require_integer_fields(item, "head", "tail")
            i = item["index"]
            if item["head"] != lows[i] or item["tail"] != target - highs[i]:
                raise ValueError("reported issue domain differs from the derived domain")
    return proof["bound"]


def price_issue_domains(groups, lower, upper, cutoffs):
    """Intersect issue cutoffs and propagate through zero- and positive-lag dependencies."""
    lows = [max(lower[i] for i in members) for members in groups.members]
    highs = [min(upper[i] for i in members) for members in groups.members]
    for cut in cutoffs:
        group = groups.group[cut["operations"][0]]
        threshold = cut["tick"]
        if cut["at_or_before"]:
            highs[group] = min(highs[group], threshold)
        else:
            lows[group] = max(lows[group], threshold + 1)
    for group in groups.order:
        for pred, lag in groups.preds[group]:
            lows[group] = max(lows[group], lows[pred] + lag)
    for group in reversed(groups.order):
        for succ, lag in groups.succs[group]:
            highs[group] = min(highs[group], highs[succ] - lag)
    return [lows[group] for group in groups.group], [highs[group] for group in groups.group]
