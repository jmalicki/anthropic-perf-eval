"""Stage 1 feature literals <-> emission plan build keys.

Stage 1 (scripts/research/stage1_features.py) chooses Boolean literals; a plan file is what a
build replays. This module is the one place that maps between them, so a plan chosen by the
literal model and a hand-written plan with the same features emit the same program.

Literals, relative to a base plan:

* globals: HR header-read, PI pointer-increments, FOLD hash-tail-fold, VC vector-constants
  (transform rules appended after the base plan's transforms in APPEND_ORDER), CP cached-pair
  broadcast (build option cached_pair_high), CF child-first packets (packet_layout);
* sites: overlap sites [round, group, arity] (packet_strided_selects), in the plan's order
  (the order is kept: it is part of what a pinned plan replays);
* execution_contract: passed through to the build options (None: the base plan's);
* offers: named option deltas from OFFERS (none registered yet).

`plan_from_literals(base, literals)` writes the build keys (top level and build_options,
which plan files carry both) and a `literals` block. `literals_from_plan(plan, base)` reads
them back and raises ValueError when a plan differs from the base in anything the literals
do not express. `build_keys(plan)` is what must match for two plans to replay the same build.
"""

from __future__ import annotations

import copy
from typing import Any, Mapping

GLOBAL_TRANSFORMS = {
    "VC": "vector-constants",
    "FOLD": "hash-tail-fold",
    "HR": "header-read",
    "PI": "pointer-increments",
}
# Appended in this order after the base plan's transforms (header-read must follow
# packet-grandchild-bank and pure-cse, #252).
APPEND_ORDER = ("VC", "FOLD", "HR", "PI")
GLOBALS = ("HR", "PI", "FOLD", "CP", "VC", "CF")
# Named option deltas: {name: {"set": {option: value}}}. A delta may only set keys no
# literal owns.
OFFERS: dict[str, dict[str, Any]] = {}
# Keys written by the literals (in the plan and in build_options).
OWNED = ("transform", "packet_layout", "packet_strided_selects", "cached_pair_high", "execution_contract")
# Plan keys that never affect the build.
NOT_BUILD = ("incumbent", "literals", "stage1")


def build_keys(plan: Mapping) -> dict:
    """The plan without the keys that do not affect the build."""
    return {k: v for k, v in plan.items() if k not in NOT_BUILD}


def _get(plan: Mapping, key: str):
    """A build option as the build reads it: the top-level key, else build_options."""
    if key in plan:
        return plan[key]
    return (plan.get("build_options") or {}).get(key)


def _set(plan: dict, key: str, value) -> None:
    """Set a build option where the plan carries it. build_options always gets it (when the plan
    has build_options). At the top level: transform, packet_layout and packet_strided_selects
    are always written there (plan files carry them top level, and the build reads the top-level
    key first); cached_pair_high and execution_contract only when the base has them there (the
    pinned plans carry them in build_options only, and the round trip must reproduce that)."""
    if key in plan or key in ("transform", "packet_layout", "packet_strided_selects"):
        plan[key] = copy.deepcopy(value)
    if "build_options" in plan:
        plan["build_options"][key] = copy.deepcopy(value)


def plan_from_literals(base: Mapping, literals: Mapping) -> dict:
    """The base plan with the literals applied, plus a `literals` block."""
    lits = normalise(literals)
    plan = copy.deepcopy(build_keys(base))
    transforms = list(_get(base, "transform") or [])
    owned = set(GLOBAL_TRANSFORMS.values())
    if owned & set(transforms):
        raise ValueError(f"base plan already applies {sorted(owned & set(transforms))}")
    transforms += [GLOBAL_TRANSFORMS[g] for g in APPEND_ORDER if lits["globals"][g]]
    _set(plan, "transform", transforms)
    if lits["globals"]["CF"]:
        _set(plan, "packet_layout", "child-first")
    if lits["globals"]["CP"]:
        _set(plan, "cached_pair_high", "broadcast")
    if lits["sites"]:
        if not lits["globals"]["CF"]:
            raise ValueError("overlap sites need child-first packets (CF)")
        _set(plan, "packet_strided_selects", lits["sites"])
    if lits["execution_contract"] is not None:
        _set(plan, "execution_contract", lits["execution_contract"])
    for name in lits["offers"]:
        if name not in OFFERS:
            raise ValueError(f"unknown offer {name!r} (registered: {sorted(OFFERS)})")
        for key, value in OFFERS[name].get("set", {}).items():
            if key in OWNED:
                raise ValueError(f"offer {name} sets {key}, which a literal owns")
            _set(plan, key, value)
    plan["literals"] = lits
    return plan


def normalise(literals: Mapping) -> dict:
    from kernel_build_args import BINDING_ONLY_EXECUTION_CONTRACTS, EXECUTION_CONTRACTS

    contract = literals.get("execution_contract")
    # Pause observability (kernel_build_args --execution-contract), not a memory contract.
    if contract is not None and contract not in EXECUTION_CONTRACTS + BINDING_ONLY_EXECUTION_CONTRACTS:
        raise ValueError(
            f"unknown execution_contract {contract!r}; expected one of "
            f"{list(EXECUTION_CONTRACTS + BINDING_ONLY_EXECUTION_CONTRACTS)}"
        )
    g = dict(literals.get("globals", {}))
    unknown = set(g) - set(GLOBALS)
    if unknown:
        raise ValueError(f"unknown globals {sorted(unknown)}")
    return {
        "globals": {k: bool(g.get(k, False)) for k in GLOBALS},
        "sites": [list(s) for s in literals.get("sites", [])],
        "execution_contract": literals.get("execution_contract"),
        "offers": sorted(literals.get("offers", [])),
    }


def literals_from_plan(plan: Mapping, base: Mapping) -> dict:
    """The literals that turn `base` into `plan`; ValueError if no literals do."""
    base_t = list(_get(base, "transform") or [])
    plan_t = list(_get(plan, "transform") or [])
    if plan_t[: len(base_t)] != base_t:
        raise ValueError(f"transforms {plan_t} do not extend the base's {base_t}")
    extra = plan_t[len(base_t) :]
    by_rule = {v: k for k, v in GLOBAL_TRANSFORMS.items()}
    if any(r not in by_rule for r in extra):
        raise ValueError(f"transforms {extra} are not literals")
    on = [by_rule[r] for r in extra]
    if on != [g for g in APPEND_ORDER if g in on]:
        raise ValueError(f"transforms {extra} are not in APPEND_ORDER")
    globals_ = {g: g in on for g in GLOBALS}
    globals_["CF"] = _get(plan, "packet_layout") == "child-first" != _get(base, "packet_layout")
    globals_["CP"] = _get(plan, "cached_pair_high") == "broadcast" != _get(base, "cached_pair_high")
    sites = (
        _get(plan, "packet_strided_selects")
        if _get(plan, "packet_strided_selects") != _get(base, "packet_strided_selects")
        else []
    )
    contract = _get(plan, "execution_contract")
    lits = {
        "globals": globals_,
        "sites": sites or [],
        "execution_contract": contract if contract != _get(base, "execution_contract") else None,
        "offers": [],
    }
    rebuilt = plan_from_literals(base, lits)
    if build_keys(rebuilt) | {"literals": None} != build_keys(plan) | {"literals": None}:
        a, b = build_keys(rebuilt), build_keys(plan)
        diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k) and k != "literals")
        if "build_options" in diff:
            ao, bo = a.get("build_options", {}), b.get("build_options", {})
            diff += [f"build_options.{k}" for k in sorted(set(ao) | set(bo)) if ao.get(k) != bo.get(k)]
        raise ValueError(f"plan differs from base + literals in {diff}")
    return normalise(lits)
