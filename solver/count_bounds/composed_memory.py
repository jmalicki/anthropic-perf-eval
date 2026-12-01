"""Compositional proof for bounded conditional memory epochs.

Condition on every shared axis. Within that valuation, each member is proved
on an arbitrary incoming image and with independent remaining selectors. The
epilogue must restore live words even if the union of its members' possible
writes was arbitrary. On failure of this stronger premise, use the unabridged
finite oracle or report UNKNOWN.
"""

from collections import Counter
from dataclasses import replace
from itertools import product
from math import prod

from .memory_effects import (
    Case,
    Check,
    Epoch,
    Footprint,
    Load,
    Original,
    Store,
    Summary,
    _run,
    _validate,
    verify,
)


def _walk(expr):
    yield expr
    if isinstance(expr, Case):
        for arm in expr.arms:
            yield from _walk(arm)
    elif isinstance(expr, Original):
        yield from _walk(expr.address)


def _parts(route):
    pieces = (
        Epoch(route.epoch.acquire, (), route.epoch.release),
        *(Epoch((), (body,), ()) for body in route.epoch.members),
    )
    seen = set()
    parts = []
    for index, epoch in enumerate(pieces):
        observed = {}
        axes = set()
        for bundle in epoch.bundles:
            for event in bundle:
                if not isinstance(event, (Load, Store)) or event.id in seen:
                    raise ValueError("duplicated or invalid event in composed epoch")
                seen.add(event.id)
                values = [event.address]
                if isinstance(event, Store):
                    values.extend(event.words)
                if event.id in route.observations:
                    if not isinstance(event, Load):
                        raise ValueError("an observed event must be a load")
                    expected = route.observations[event.id]
                    if index and any(
                        isinstance(v, Original)
                        for expr in expected
                        for v in _walk(expr)
                    ):
                        raise ValueError(
                            "member references original epoch memory; requires whole-epoch check"
                        )
                    observed[event.id] = expected
                    values.extend(expected)
                for expr in values:
                    for node in _walk(expr):
                        if isinstance(node, Case):
                            if (
                                node.key not in route.axes
                                or len(node.arms) != route.axes[node.key]
                            ):
                                raise ValueError("invalid finite case")
                            axes.add(node.key)
        parts.append((replace(route, epoch=epoch, observations=observed), axes))
    if set(route.observations) - seen:
        raise ValueError("missing observed load")
    return parts


def _assignments(keys, domains):
    names = sorted(keys)
    for row in product(*(range(domains[k]) for k in names)):
        yield dict(zip(names, row))


def _combine(target, other, *, serial):
    """Exact union across independent pieces; intersect must across alternatives."""

    def merge(a, b):
        a.may.update(b.may)
        if a.must is None:
            a.must = set(b.must)
        elif serial:
            a.must.update(b.must)
        else:
            a.must.intersection_update(b.must)

    merge(target.reads, other.reads)
    merge(target.writes, other.writes)
    for k, fp in other.events.items():
        merge(target.events.setdefault(k, Footprint()), fp)
    for k, providers in other.origins.items():
        target.origins.setdefault(k, set()).update(providers)


def verify_composed(route, layouts, *, case_limit=4096):
    """Verify finite domains without multiplying independent member valuations."""
    layouts = _validate(route, layouts, case_limit)
    domain = prod(route.axes.values()) * len(layouts)
    checked = 0

    def fallback(reason):
        remaining = case_limit - checked
        if domain <= remaining:
            result = verify(route, layouts, case_limit=remaining)
            result.method = "whole-epoch fallback"
            result.cases += checked
            return result
        return Check(
            "UNKNOWN",
            checked,
            detail=f"{reason}; whole-epoch oracle needs {domain} cases",
            method="compositional",
            domain_cases=domain,
        )

    try:
        parts = _parts(route)
    except ValueError as exc:
        return fallback(str(exc))
    counts = Counter(k for _, keys in parts for k in keys)
    shared = {k for k, n in counts.items() if n > 1}

    def cardinality(keys):
        return prod(route.axes[k] for k in keys)

    work = (
        len(layouts)
        * cardinality(shared)
        * sum(cardinality(keys - shared) for _, keys in parts)
    )
    if work > case_limit:
        return fallback(f"{work} component cases exceed {case_limit}")
    summaries = {}
    frame, frame_axes = parts[0]
    for layout in layouts:
        report = Summary()
        interior = replace(layout, discard=layout.owned)
        for common in _assignments(shared, route.axes):
            combined = Summary()
            for body, axes in parts[1:]:
                summary = Summary()
                for local in _assignments(axes - shared, route.axes):
                    checked += 1
                    try:
                        _run(body, interior, common | local, summary)
                    except ValueError as exc:
                        return fallback(f"member not independent: {exc}")
                _combine(combined, summary, serial=True)
            frame_summary = Summary()
            for local in _assignments(frame_axes - shared, route.axes):
                checked += 1
                try:
                    _run(
                        frame,
                        layout,
                        common | local,
                        frame_summary,
                        clobber_after_acquire=combined.writes.may,
                    )
                except ValueError as exc:
                    return fallback(
                        f"shared frame did not survive arbitrary member writes: {exc}"
                    )
            _combine(combined, frame_summary, serial=True)
            _combine(report, combined, serial=False)
        summaries[layout.name] = report
    return Check(
        "VERIFIED", checked, summaries, method="compositional", domain_cases=domain
    )
