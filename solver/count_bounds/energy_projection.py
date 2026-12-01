"""Instantiate the registered Stage 2 issue -> Stage 1 interval-energy rule."""

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path

from .instance import ENGINES, VEC

RULE = "count-bounds/interval-energy@1"
MANIFEST = Path(__file__).with_name("interval_energy.json")
MANIFEST_SHA256 = "6d1c099e2ec1dc4b7d28b6bfb8f19968c2d051db9c58624ad04a841885b9de72"
# Stage 1 emits CP-SAT integer domains. Keep room for signed expression differences.
MAX_BOUND = (1 << 62) - 1
REFERENCE = f"{RULE}#{MANIFEST_SHA256}"


@cache
def issue_modes(engine, shiftable):
    """All possible (physical engine, simultaneous slots) for one issued operation."""
    if shiftable:
        if engine != "valu":
            raise ValueError("only VALU operations have a scalar issue alternative")
        return (("valu", 1), ("alu", VEC))
    if engine == "none":
        return ()
    if engine not in ENGINES:
        raise ValueError(f"unknown issue engine {engine!r}")
    return ((engine, 1),)


@cache
def _registered_lanes():
    raw = MANIFEST.read_bytes()
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError("interval-energy proof manifest digest mismatch")
    record = json.loads(raw)
    if record["rule"] != RULE:
        raise ValueError("unrecognized interval-energy rule")
    return record["vector_lanes"]


def _projection(prices):
    if not prices.keys() <= ENGINES or any(type(p) is not int or not 0 <= p <= MAX_BOUND for p in prices.values()):
        raise ValueError("interval energy requires nonnegative integer prices on physical engines")

    @cache
    def minimum_charge(engine, shiftable):
        return min((prices.get(e, 0) * n for e, n in issue_modes(engine, shiftable)), default=0)

    def free(capacity, background):
        return sum(p * (capacity[e] - background.get(e, 0)) for e, p in prices.items())

    return minimum_charge, free


# Each pair supplies the (lower charge, available capacity) terms of the same price vector.
SETS = {
    "arith": _projection({"valu": VEC, "alu": 1}),
    "valu_fixed": _projection({"valu": 1}),
    **{e: _projection({e: 1}) for e in ("flow", "load", "store", "alu")},
}


def bind_machine(inst, *, lanes=VEC):
    """Check the registered target and its numeric domain before emitting any R3 rows."""
    if type(lanes) is not int or lanes != _registered_lanes() or lanes != VEC:
        raise ValueError("interval-energy target vector width mismatch")
    caps = inst["resources"]
    if caps.keys() != ENGINES or any(type(n) is not int or not 0 <= n <= MAX_BOUND for n in caps.values()):
        raise ValueError("interval-energy requires a nonnegative bounded integer capacity for every engine")
    horizon = inst["horizon"]
    if type(horizon) is not int or not 1 <= horizon <= MAX_BOUND:
        raise ValueError("interval-energy requires a positive bounded integer horizon")
    for engine, uses in inst.get("background", {}).get("usage", {}).items():
        if engine not in caps or any(type(n) is not int or not 0 <= n <= MAX_BOUND for n in uses.values()):
            raise ValueError("invalid fixed issue demand for interval energy")
    if any(free(caps, {}) * horizon > MAX_BOUND for _, free in SETS.values()):
        raise ValueError("interval-energy capacity exceeds signed model domain")
