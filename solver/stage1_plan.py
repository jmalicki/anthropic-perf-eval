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
* banks_off: disabled groups in the calibrated R7 bank cover, written as an explicit
  packet_grandchild_bank_sites mask;
* records: [depth, group] users of independently calibrated packet record templates.
  record_templates supplies the native descriptor for each chosen record:d3 / record:d5.
  A template may declare replace_family_rounds when its calibration includes replacing all
  packet-family uses of each selected group. The emitted mask is packet_family_exclude.
* execution_contract: passed through to the build options (None: the base plan's);
* memory_contract: the native memory contract, when supplied;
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
BANK_SITES = "packet_grandchild_bank_sites"
BANK_LIMIT = "packet_grandchild_bank_limit"
BANK_ROUND = 7
GROUPS = 32
RECORDS = "packet_records"
FAMILY_EXCLUDE = "packet_family_exclude"
RECORD_DEPTHS = (3, 5)
RECORD_TEMPLATE_KEYS = {
    "depth",
    "offset",
    "fields",
    "lookup",
    "lease_values",
    "lookbehind",
    "stride",
    "tree_resident",
    "replace_family_rounds",
}
STRUCTURAL_OPTIONS = (BANK_SITES, BANK_LIMIT, RECORDS, FAMILY_EXCLUDE, "memory_contract")
# Keys written by the literals (in the plan and in build_options).
OWNED = (
    "transform",
    "packet_layout",
    "packet_strided_selects",
    "cached_pair_high",
    "execution_contract",
) + STRUCTURAL_OPTIONS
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
    and structural options are always written there (the build reads the top-level
    key first); cached_pair_high and execution_contract only when the base has them there (the
    pinned plans carry them in build_options only, and the round trip must reproduce that)."""
    if key in plan or key in ("transform", "packet_layout", "packet_strided_selects") + STRUCTURAL_OPTIONS:
        plan[key] = copy.deepcopy(value)
    if "build_options" in plan:
        plan["build_options"][key] = copy.deepcopy(value)


def _structural_shape(base: Mapping) -> tuple[int, int]:
    """The finite model uses 32 groups. Check the plan and any shape in its native options."""
    rounds, groups, height = (_get(base, key) for key in ("rounds", "groups", "forest_height"))
    opts = base.get("build_options") or {}
    if groups != GROUPS or opts.get("batch_size", 8 * GROUPS) != 8 * GROUPS:
        raise ValueError(f"Stage 1 structural choices need a base plan with {GROUPS} groups")
    if (
        type(rounds) is not int
        or type(height) is not int
        or opts.get("rounds", rounds) != rounds
        or opts.get("forest_height", height) != height
    ):
        raise ValueError("Stage 1 structural choices need consistent base plan rounds and forest_height")
    return rounds, height


def _bank_sites(sites, rounds: int) -> set[tuple[int, int]]:
    if not isinstance(sites, (list, tuple)) or any(
        not isinstance(site, (list, tuple))
        or len(site) != 2
        or any(type(n) is not int for n in site)
        or not 0 <= site[0] < rounds
        or not 0 <= site[1] < GROUPS
        for site in sites
    ):
        raise ValueError("grandchild bank sites must be valid [round, group] pairs")
    mask = set(map(tuple, sites))
    if len(mask) != len(sites):
        raise ValueError("grandchild bank sites must be distinct")
    return mask


def _bank_baseline(base: Mapping, rounds: int, height: int) -> set[tuple[int, int]]:
    full = {(BANK_ROUND, g) for g in range(GROUPS)}
    if min(rounds - 1, height) < BANK_ROUND or "packet-grandchild-bank" not in (_get(base, "transform") or ()):
        raise ValueError("bank_off requires a base plan with packet-grandchild-bank at round 7")
    mask, limit = _get(base, BANK_SITES), _get(base, BANK_LIMIT)
    if mask is not None:
        actual = _bank_sites(mask, rounds)
        if limit is None and full <= actual:
            return actual
    elif (
        (limit == GROUPS or (limit is None and rounds <= height + 1 + BANK_ROUND))
        and _get(base, "packet_groups") == GROUPS
        and _get(base, "packet_levels") == 3
        and _get(base, "packet_third_level_groups") in (None, GROUPS)
        and not _get(base, "packet_family_exclude")
    ):
        return full
    raise ValueError("bank_off requires the calibrated baseline with all 32 round-7 grandchild banks")


def _record_templates(raw, selected: set[int]) -> dict:
    if not isinstance(raw, Mapping):
        raise ValueError("record_templates must map record:d3 / record:d5 to native descriptors")
    templates = {}
    for depth in sorted(selected):
        key = f"record:d{depth}"
        record = raw.get(key)
        if not isinstance(record, Mapping):
            raise ValueError(f"selected {key} needs a calibrated native descriptor in record_templates")
        if (
            record.keys() - RECORD_TEMPLATE_KEYS
            or record.get("lookup", "mirrored") != "mirrored"
            or record.get("depth") != depth
            or type(record.get("offset")) is not int
            or record["offset"] < 0
        ):
            raise ValueError(
                f"{key} needs an independent packet record descriptor with its calibrated depth, offset and fields"
            )
        fields = record.get("fields")
        if (
            not isinstance(fields, (list, tuple))
            or any(type(f) is not int for f in fields)
            or sorted(fields) != [0, 1, 2]
        ):
            raise ValueError(f"{key} packet record fields must cover the record exactly")
        stride = record.get("stride")
        if stride is not None and (type(stride) is not int or not 3 <= stride <= 8):
            raise ValueError(f"{key} packet record stride must be between 3 and 8")
        templates[key] = copy.deepcopy(dict(record))
        if "replace_family_rounds" in record:
            visits = record["replace_family_rounds"]
            if (
                not isinstance(visits, (list, tuple))
                or not visits
                or any(type(rnd) is not int or rnd < 0 for rnd in visits)
                or len(set(visits)) != len(visits)
            ):
                raise ValueError(f"{key} replace_family_rounds must give the distinct calibrated round indices")
            templates[key]["replace_family_rounds"] = sorted(visits)
    return templates


def _family_rounds(base: Mapping, group: int, rounds: int, height: int) -> list[int]:
    """Packet-family visits removed by the native per-group exclusion."""
    if group in (_get(base, FAMILY_EXCLUDE) or ()):
        return []
    shallow = _get(base, "shallow_packet_groups") or ()
    deep_groups = _get(base, "packet_groups") or 0
    third = _get(base, "packet_third_level_groups")
    deep_levels = _get(base, "packet_levels") or 2
    if third is not None and group >= third:
        deep_levels = min(deep_levels, 2)
    uses = []
    for rnd in range(rounds):
        visit, depth = divmod(rnd, height + 1)
        start = rnd - depth
        if 3 <= depth < 5 and visit < len(shallow) and group < shallow[visit] and start + 4 < rounds:
            uses.append(rnd)
        if 5 <= depth < 5 + deep_levels and group < deep_groups and start + 6 < rounds:
            uses.append(rnd)
    return uses


def _apply_structural(base: Mapping, plan: dict, lits: dict) -> None:
    disabled = set(lits.get("banks_off", ()))
    records = lits.get("records", ())
    if not disabled and not records:
        return
    rounds, height = _structural_shape(base)
    if disabled:
        baseline = _bank_baseline(base, rounds, height)
        remaining = baseline - {(BANK_ROUND, group) for group in disabled}
        for rnd, group in _get(base, "packet_child_shared_bank_sites") or ():
            if rnd == BANK_ROUND - 1 and group in disabled:
                raise ValueError(
                    f"bank_off cannot remove group {group}'s bank while its shared child is in the base plan"
                )
        _set(plan, BANK_LIMIT, None)
        _set(plan, BANK_SITES, [list(site) for site in sorted(remaining)])
    if records:
        if _get(base, RECORDS):
            raise ValueError("record literals require a base plan without packet records")
        if len(disabled) != GROUPS:
            raise ValueError("record literals require all modeled round-7 banks off")
        overlaps = {site[1] for site in (_get(plan, "packet_strided_selects") or ())}
        if overlaps.intersection(group for _, group in records):
            raise ValueError("a record user cannot also use a strided overlap site")
        native, replacements = [], []
        for key, template in lits["record_templates"].items():
            depth = template["depth"]
            if depth >= height or depth + 1 >= rounds:
                raise ValueError(f"base plan does not visit both levels of {key}")
            users = [group for d, group in records if d == depth]
            remaining = dict(template)
            expected = remaining.pop("replace_family_rounds", None)
            for group in users:
                actual = _family_rounds(base, group, rounds, height)
                if expected is not None:
                    if expected != actual:
                        raise ValueError(
                            f"{key} group {group} requires replacement calibration for family rounds {actual}"
                        )
                    if sum(g == group for _, g in records) != 1:
                        raise ValueError(
                            f"{key} group {group} cannot price family replacement with another selected record"
                        )
                    replacements.extend((rnd, group) for rnd in actual)
                elif any(rnd % (height + 1) in (depth, depth + 1) for rnd in actual):
                    raise ValueError(
                        f"{key} group {group} needs calibrated replace_family_rounds to displace the packet family"
                    )
            native.append(remaining | {"users": users})
        _set(plan, RECORDS, native)
        if replacements:
            excluded = set(_get(base, FAMILY_EXCLUDE) or ()) | {group for _, group in replacements}
            _set(plan, FAMILY_EXCLUDE, sorted(excluded))
            lits["replaced_family_sites"] = [list(site) for site in sorted(replacements)]


def plan_from_literals(base: Mapping, literals: Mapping) -> dict:
    """The base plan with the literals applied, plus a `literals` block."""
    lits = normalise(literals)
    if lits.get("memory_contract") == _get(base, "memory_contract"):
        lits.pop("memory_contract", None)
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
    if "memory_contract" in lits:
        _set(plan, "memory_contract", lits["memory_contract"])
    _apply_structural(base, plan, lits)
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
    out = {
        "globals": {k: bool(g.get(k, False)) for k in GLOBALS},
        "sites": [list(s) for s in literals.get("sites", [])],
        "execution_contract": literals.get("execution_contract"),
        "offers": sorted(literals.get("offers", [])),
    }
    banks = literals.get("banks_off", [])
    if not isinstance(banks, (list, tuple)) or any(type(g) is not int or not 0 <= g < GROUPS for g in banks):
        raise ValueError("banks_off must contain group IDs within the calibrated bank cover")
    if len(set(banks)) != len(banks):
        raise ValueError("banks_off must contain distinct groups")
    if banks:
        out["banks_off"] = sorted(banks)
    records = literals.get("records", [])
    if not isinstance(records, (list, tuple)) or any(
        not isinstance(site, (list, tuple))
        or len(site) != 2
        or type(site[0]) is not int
        or site[0] not in RECORD_DEPTHS
        or type(site[1]) is not int
        or not 0 <= site[1] < GROUPS
        for site in records
    ):
        raise ValueError("records must contain [depth, group] pairs for the calibrated record sites")
    record_sites = set(map(tuple, records))
    if len(record_sites) != len(records):
        raise ValueError("records must contain distinct sites")
    if records:
        out["records"] = [list(site) for site in sorted(record_sites)]
        out["record_templates"] = _record_templates(literals.get("record_templates", {}), {d for d, _ in record_sites})
    memory_contract = literals.get("memory_contract")
    if memory_contract is not None:
        from solver.memory_contract import MemoryContract

        if not isinstance(memory_contract, str):
            raise ValueError("Stage 1 choices need a named memory_contract preset")
        MemoryContract.preset(memory_contract)
        out["memory_contract"] = memory_contract
    return out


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
    if _get(plan, "memory_contract") != _get(base, "memory_contract"):
        lits["memory_contract"] = _get(plan, "memory_contract")
    mask = _get(plan, BANK_SITES)
    if mask is not None and mask != _get(base, BANK_SITES):
        rounds, height = _structural_shape(base)
        baseline = _bank_baseline(base, rounds, height)
        lits["banks_off"] = [g for rnd, g in sorted(baseline - _bank_sites(mask, rounds)) if rnd == BANK_ROUND]
    records = _get(plan, RECORDS)
    if records and records != _get(base, RECORDS):
        if any(not isinstance(record, Mapping) or not record.get("users") for record in records):
            raise ValueError("packet records must have explicit users to round trip through record literals")
        lits["records"] = [[record["depth"], group] for record in records for group in record["users"]]
        lits["record_templates"] = {
            f"record:d{record['depth']}": {k: v for k, v in record.items() if k != "users"} for record in records
        }
        excluded = set(_get(plan, FAMILY_EXCLUDE) or ()) - set(_get(base, FAMILY_EXCLUDE) or ())
        if excluded:
            rounds, height = _structural_shape(base)
            for record in records:
                if users := excluded.intersection(record["users"]):
                    key = f"record:d{record['depth']}"
                    lits["record_templates"][key]["replace_family_rounds"] = _family_rounds(
                        base, min(users), rounds, height
                    )
    rebuilt = plan_from_literals(base, lits)
    if build_keys(rebuilt) | {"literals": None} != build_keys(plan) | {"literals": None}:
        a, b = build_keys(rebuilt), build_keys(plan)
        diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k) and k != "literals")
        if "build_options" in diff:
            ao, bo = a.get("build_options", {}), b.get("build_options", {})
            diff += [f"build_options.{k}" for k in sorted(set(ao) | set(bo)) if ao.get(k) != bo.get(k)]
        raise ValueError(f"plan differs from base + literals in {diff}")
    return rebuilt["literals"]
