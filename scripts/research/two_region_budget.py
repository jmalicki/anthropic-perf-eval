"""Run a sampled, physical issue-count screen on optional two-region covers."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from ortools.sat.python import cp_model

from problem import VLEN
from scripts.research.public_d5_d9_cone import PINS
from scripts.research.ssa_slot_cut import CAPACITY
from solver.count_bounds.providers import Port


NATIVE_902_GROUP = 23
NATIVE_902_SHA = "1f0969776dd28ca8039cc034659a6b8a234aea695e564b429c4c74887f3032bd"


def combine(*rows):
    return {engine: sum(row.get(engine, 0) for row in rows) for engine in CAPACITY}


def difference(left, right):
    return {engine: left[engine] - right.get(engine, 0) for engine in CAPACITY}


def resources(row, pooled):
    if pooled:
        return {
            "arith": row["alu"] + VLEN * row["valu"],
            "load": row["load"],
            "store": row["store"],
            "flow": row["flow"],
        }
    return {engine: row[engine] for engine in CAPACITY}


def budget_cover(covers, path_rows, setup_users, *, required=(), pooled, target):
    """Select an exact cover and reuse each setup once per observed path.

    Each candidate covers typed ports and supplies a nonnegative physical
    resource vector in each scenario. Callers certify meaning and ownership of
    the ports. This model places neither operations nor scratch values.
    """
    if not covers or not path_rows:
        raise ValueError("provide at least one cover candidate and one path")
    if covers.keys() & setup_users.keys() or "exterior" in covers.keys() | setup_users.keys():
        raise ValueError("provider, setup and exterior names must be distinct")
    model = cp_model.CpModel()
    selected = {name: model.NewBoolVar(name) for name in covers}
    producers = defaultdict(list)
    for name, ports in covers.items():
        if not ports or len(set(ports)) != len(ports):
            raise ValueError(f"{name} must cover distinct ports")
        for port in ports:
            producers[port].append(selected[name])
    for choices in producers.values():
        model.AddExactlyOne(choices)
    setups = {name: model.NewBoolVar(name) for name in setup_users}
    for name, value in setups.items():
        model.AddMaxEquality(value, [selected[user] for user in setup_users[name]])
    for name in required:
        model.Add(selected[name] == 1)

    capacity = resources(CAPACITY, pooled)
    switches = selected | setups
    if any(
        set(row) != {"exterior", *switches} or any(row[name][e] < 0 for name in row for e in CAPACITY)
        for row in path_rows.values()
    ):
        raise ValueError("incomplete or negative path budget")
    expressions = {
        path: {
            engine: resources(rows["exterior"], pooled)[engine]
            + sum(resources(rows[name], pooled)[engine] * switch for name, switch in switches.items())
            for engine in capacity
        }
        for path, rows in path_rows.items()
    }
    conservative_limit = max(
        (sum(resources(row, pooled)[e] for row in rows.values()) + cap - 1) // cap
        for rows in path_rows.values()
        for e, cap in capacity.items()
    )
    horizon = model.NewIntVar(0, conservative_limit, "cycle_count_floor")
    for row in expressions.values():
        for engine, cap in capacity.items():
            model.Add(row[engine] <= cap * horizon)
    model.Minimize(horizon)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    status = solver.Solve(model)
    if status != cp_model.OPTIMAL:
        return {"status": solver.StatusName(status)}
    issue_rows = {
        path: {engine: solver.Value(expr) for engine, expr in row.items()} for path, row in expressions.items()
    }
    bound = solver.Value(horizon)
    return {
        "status": solver.StatusName(status),
        "cycle_count_floor": bound,
        "at_target": "count-feasible" if bound <= target else "count-infeasible",
        "cover": [name for name, var in selected.items() if solver.Value(var)],
        "per_path": issue_rows,
        "slack_at_target": {
            engine: min(cap * target - row[engine] for row in issue_rows.values()) for engine, cap in capacity.items()
        },
    }


def shallow_matches(run, native):
    """Match exact original spans, independent of physical tree base."""
    raw_spans = {tuple(row["tree_words"]): row["slot"] for row in native["loads"]}
    matches = []
    for row in run["late_load_sites"]:
        nodes = [word["tree_word"] for word in row["words"]]
        if (
            row["opcode"] == "vload"
            and not row["shared_with_deep"]
            and len(nodes) == VLEN
            and None not in nodes
            and nodes == list(range(nodes[0], nodes[0] + VLEN))
            and tuple(nodes) in raw_spans
        ):
            matches.append(
                {
                    "donor_site": row["issue"],
                    "native_site": raw_spans[tuple(nodes)],
                    "first_tree_word": nodes[0],
                }
            )
    return matches


def screen(audit, deep, native, observed, *, horizon, woven, splice_group=None):
    key = "woven_guarded_retained" if woven else "retained"
    exterior = combine(deep[key])
    late_groups = audit["public"][0]["groups"]
    groups = set(late_groups)
    if splice_group is not None:
        groups.add(splice_group)
    baseline = {group: observed["per_group"][str(group)]["through_r15_prehash"] for group in sorted(groups)}
    for cost in baseline.values():
        exterior = difference(exterior, cost)

    def ports(group):
        return tuple(
            Port(f"hash-input:{round_}:{group}:{lane}", "exact-prehash-word")
            for round_ in (14, 15)
            for lane in range(VLEN)
        )

    deep_port = (
        *(Port(f"D{depth}:256-prehash-words", "exact-prehash-words") for depth in range(5, 10)),
        Port("D10:256-vload-starts", "physical-load-starts"),
    )
    if woven:
        deep_port += (Port("D10:256-true-state-words", "true-hash-state"),)
    covers = {"native-deep": deep_port, "861-deep": deep_port}
    covers.update({f"native:{g}": ports(g) for g in baseline})
    covers["861-packed"] = tuple(port for g in late_groups for port in ports(g))
    if splice_group is not None:
        covers["native-902-splice"] = ports(splice_group)

    deep_budget = 2 * horizon - deep[key]["load"]
    overlap_rows = {r["seed"]: r for r in native["comparison"]}
    shallow = {r["seed"]: shallow_matches(r, native["native"]) for r in audit["public"]}
    exact_deep = {}
    for run in audit["public"]:
        match = overlap_rows[run["seed"]]["original_word_overlaps"]
        exact_deep[run["seed"]] = sum(bool(row["covering_native_slots"]) for row in match)
    combined = ("861-deep", "861-packed")
    joint_only = combined + (
        (f"native:{splice_group}",) if splice_group is not None and splice_group not in late_groups else ()
    )
    shared_id = "shared-861-issues"

    def scenario(*, assumed_deficit=None, repacked=False, use_shallow=True, adapters=False):
        by_path = {}
        for run in audit["public"]:
            seed = run["seed"]
            common = combine(run["shared_issues"])
            deep_donor = combine(run["deep"]["issued"])
            if repacked:
                deep_donor["load"] = overlap_rows[seed]["warm_plus_minimum_extra_original_tree_loads"]
            elif assumed_deficit is not None:
                deep_donor["load"] = deep_budget + assumed_deficit
            else:
                deep_donor["load"] -= exact_deep[seed]
            if adapters:
                # Conditional price for two unfused full-width XOR adapters.
                # Fixed binding uses vector XOR; the pooled cost is 512 lanes.
                deep_donor["valu"] += 2 * 256 // VLEN
            late_donor = combine(run["late"]["issued"])
            if use_shallow:
                late_donor["load"] -= len(shallow[seed])
            if repacked:
                shared_loads = [load for load in run["late_load_sites"] if load["shared_with_deep"]]
                if any(
                    not site["words"] or any(word["writer"] is None for word in site["words"]) for site in shared_loads
                ):
                    raise ValueError("optimistic written-version grant cannot cover a shared LOAD")
                # At the repacked point these shared written-version reads are
                # free for the joint cover, as in the D5 raw-cover lower bound.
                late_donor["load"] -= common["load"]
                common["load"] = 0
            rows = {
                "exterior": exterior,
                "native-deep": combine(deep["replaced"]),
                "861-deep": difference(deep_donor, common),
                "861-packed": difference(late_donor, common),
                shared_id: common,
            }
            rows.update({f"native:{g}": combine(cost) for g, cost in baseline.items()})
            if splice_group is not None:
                frame = native["native"]["header"]
                measured = next(r for r in audit["native_dispatch"] if (r["header"], r["seed"]) == (frame, seed))
                before, after = measured["measurements"]
                rows["native-902-splice"] = combine(baseline[splice_group], difference(after, before))
            by_path[str(seed)] = rows
        return by_path

    def solve(rows, required=()):
        return {
            kind: budget_cover(
                covers, rows, {shared_id: combined}, required=required, pooled=(kind == "pooled"), target=horizon
            )
            for kind in ("pooled", "fixed_binding")
        }

    return {
        "target": horizon,
        "header": native["native"]["header"],
        "woven": woven,
        "deep_raw_reuse": exact_deep,
        "late_raw_reuse": shallow,
        "deep_alone": solve(scenario(), ("861-deep", *(f"native:{group}" for group in groups))),
        "optional_literal": solve(scenario()),
        "joint_literal": solve(scenario(), joint_only),
        "joint_literal_without_late_raw_reuse": solve(scenario(use_shallow=False), joint_only),
        "joint_literal_with_two_unfused_xors": solve(scenario(adapters=True), joint_only),
        "joint_repacked": {
            "deep_load_deficit": {
                seed: overlap_rows[seed]["warm_plus_minimum_extra_original_tree_loads"] - deep_budget
                for seed in overlap_rows
            },
            "with_late_raw_reuse": solve(scenario(repacked=True), joint_only),
            "without_late_raw_reuse": solve(scenario(repacked=True, use_shallow=False), joint_only),
        },
        "joint_sensitivity": {
            str(deficit): {
                "with_late_raw_reuse": solve(scenario(assumed_deficit=deficit), joint_only),
                "without_late_raw_reuse": solve(scenario(assumed_deficit=deficit, use_shallow=False), joint_only),
            }
            for deficit in (18, 26, 27, 28, 29)
        },
        "native_splice_with_deep": (
            solve(scenario(), ("861-deep", "native-902-splice", *(f"native:{group}" for group in late_groups)))
            if splice_group is not None and splice_group not in late_groups
            else None
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path_audit", type=Path)
    parser.add_argument("deep_budget", type=Path)
    parser.add_argument("raw_load_overlap", type=Path)
    parser.add_argument("native_prefix")
    parser.add_argument("--woven", action="store_true")
    parser.add_argument("--splice-group", type=int, help="optional measured #196 group, for the matching portable tape")
    args = parser.parse_args()
    audit, budget, overlap = (
        json.loads(path.read_bytes()) for path in (args.path_audit, args.deep_budget, args.raw_load_overlap)
    )
    deep = budget["guarded"][str(overlap["native"]["header"])] if args.woven else budget["graded"]
    if audit["instruction_sha256"] != PINS[861] or overlap["instruction_sha256"] != PINS[861]:
        raise ValueError("both receipts must describe the pinned public 861 donor")
    for digest in ("kernel_sha256", "ssa_sha256"):
        if deep[digest] != overlap["native"][digest]:
            raise ValueError("raw-word matches refer to a different native capture")
    path_seeds = {row["seed"] for row in audit["public"]}
    setup_seeds = {row["seed"] for row in overlap["comparison"]}
    if (
        not path_seeds
        or path_seeds != setup_seeds
        or len(path_seeds) != len(audit["public"])
        or len(setup_seeds) != len(overlap["comparison"])
    ):
        raise ValueError("path and setup receipts need the same unique seeds")
    if args.splice_group is not None and (
        args.woven
        or args.splice_group != NATIVE_902_GROUP
        or audit["native_dispatch_input_sha256"] != [deep["kernel_sha256"], NATIVE_902_SHA]
    ):
        raise ValueError("the measured splice only belongs to its pinned portable image and group")
    observed = audit["native"][args.native_prefix]
    if any(observed[key] != deep[key] for key in ("kernel_sha256", "ssa_sha256")):
        raise ValueError("late cut refers to a different native capture")
    if args.woven and not observed["woven_late_slot_changes_disjoint"]:
        raise ValueError("woven edits have not been checked against this late cut")
    print(
        json.dumps(
            screen(
                audit,
                deep,
                overlap,
                observed,
                horizon=budget["horizon"],
                woven=args.woven,
                splice_group=args.splice_group,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
