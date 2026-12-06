"""Prove two mandatory LOAD dates under tight terminal store credit at H882."""

import argparse
from collections import Counter, defaultdict
from itertools import combinations
import json
from pathlib import Path
import runpy

FRONTIER = runpy.run_path(str(Path(__file__).resolve().parents[1] / "native-w4-service-frontier/study.py"))
from endpoint import WEIGHT, read_model, require  # noqa: E402


def implications(model):
    clauses = set()
    edges = defaultdict(set)
    for row in model.proto.constraints:
        if not row.has_bool_or() or row.enforcement_literal or len(row.bool_or.literals) != 2:
            continue
        a, b = row.bool_or.literals
        clauses.add(frozenset((a, b)))
        if a >= 0 > b:
            edges[~b].add(a)
        elif b >= 0 > a:
            edges[~a].add(b)
    return clauses, edges


def reach(edges, start):
    pending = [start]
    visited = {start}
    while pending:
        for after in edges[pending.pop()] - visited:
            visited.add(after)
            pending.append(after)
    return visited


def gate_cover(requirements):
    pool = sorted(set().union(*requirements.values()))
    result = []
    for vectors in range(3, 6):
        budget = 5 - vectors
        counts = [
            sum(gates <= set(chosen) for gates in requirements.values())
            for size in range(budget + 1)
            for chosen in combinations(pool, size)
        ]
        alu = max(counts)
        result.append(
            {
                "nonchain_vectors": vectors,
                "gate_budget": budget,
                "subsets": len(counts),
                "alu_upper": alu,
                "work_upper": 24 + 8 * vectors + alu,
            }
        )
    return result


def clock_audit(raw):
    vacancy_path = Path(__file__).resolve().parents[1] / "native-proof-strength/middle_vacancies.py"
    vacancies, _, _, _ = runpy.run_path(str(vacancy_path))["audit"](raw)
    tight = [row for row in vacancies["cases"] if row["weighted_vacancies_upper"] == 3]
    require(
        len(tight) == 6
        and all(
            row["prefix_required"] == 71
            and row["valu_vacancies_upper"] == 0
            and row["penultimate_stores"] + 3 * row["final_stores"] == row["charged"] + 3
            for row in tight
        )
        and vacancies["middle"] == [3, 879]
        and vacancies["charged_bounds_hull"][0] >= 4,
        "missing tight terminal-credit cases",
    )
    model, (proto, bounds, ordinary, _, tasks), symbols, _, _, _ = FRONTIER["build"](raw, 0)
    name = {i: var.name for i, var in enumerate(proto.variables)}
    by_name = {label: i for i, label in name.items() if label}
    clauses, edges = implications(model)
    threshold = {key: symbol.index for key, symbol in symbols["thresholds"].items()}
    coordinate = {i: (name[key[0]], key[1]) for key, i in threshold.items()}
    by_clock = defaultdict(list)
    charge = Counter()
    for engine, clock, guard in tasks:
        by_clock[name[clock]].append((engine, guard))
        charge[guard] += WEIGHT.get(engine, 0)
    load_flow = {
        clock for clock, arms in by_clock.items() if {engine for engine, _ in arms} <= {"cumul_load", "cumul_flow"}
    }
    for clock in ("c1", "c3", "c24"):
        require(by_clock[clock] == [("cumul_load", None)], "source gate must be a mandatory LOAD")
    require(bounds[by_name["c1"]] == 0 and bounds[by_name["c24"]] == 1, "unexpected mandatory LOAD releases")
    # A fixed projection threshold at these dates implies a unique start in the
    # prefix whenever the source interval is present. Check that each gate's
    # LOAD/FLOW arms are exhaustive before charging it to these resources.
    load_flow = {
        clock
        for clock in load_flow
        if len(by_clock[clock]) == 1
        and by_clock[clock][0][1] is None
        or len(by_clock[clock]) == 2
        and all(guard is not None for _, guard in by_clock[clock])
        and sorted(guard for _, guard in by_clock[clock])[0] == ~max(guard for _, guard in by_clock[clock])
    }

    def ancestors(clock, tick):
        return {coordinate[i] for i in reach(edges, threshold[by_name[clock], tick]) if i in coordinate}

    def gate_by(ancestors_of_clock, clock, tick):
        return any(gate == clock and date <= tick for gate, date in ancestors_of_clock)

    for clock in ("c1", "c3", "c24"):
        require(clock in load_flow, "missing mandatory LOAD gate")
    require("c2" in load_flow and gate_by(ancestors("c3", 1), "c2", 0), "missing two-slot independent fork")
    require(gate_by(ancestors("c3", 2), "c2", 1), "missing postponed c3 fork implication")

    for clock in ("c28", "c50"):
        group = [by_name[f"const_choice_enc_{clock[1:]}_{arm}"] for arm in range(3)]
        require(
            set(by_clock[clock]) == set(zip(("cumul_load", "cumul_flow", "cumul_alu"), group, strict=True))
            and any(
                row.HasField("linear")
                and not row.enforcement_literal
                and list(row.linear.vars) == group
                and list(row.linear.coeffs) == [1, 1, 1]
                and list(row.linear.domain) == [1, 1]
                for row in proto.constraints
            ),
            "missing exhaustive ternary issue modes",
        )
        guard = group[2]
        require(
            frozenset((~threshold[by_name[clock], 0], ~symbols["guards"][guard].index)) in clauses,
            "missing ternary tick-zero exclusion",
        )
    by_vector = {
        name[clock]: bounds[clock] for engine, clock, _ in tasks if engine == "cumul_valu" and bounds[clock] <= 3
    }
    require(
        [by_vector[f"c{site}"] for site in range(10, 15)] == [0, 1, 2, 3, 3]
        and len(by_vector) == sum(engine == "cumul_valu" and bounds[clock] <= 3 for engine, clock, _ in tasks),
        "missing early shift chain",
    )
    helpers = {"c875": ("c24", 1), "c2164": ("c2162", 0), "c7132": ("c28", 0)}
    broadcasts = {}
    later = []
    for clock, release in by_vector.items():
        if clock in {f"c{i}" for i in range(10, 15)}:
            continue
        if clock in helpers:
            gate, date = helpers[clock]
            require(gate_by(ancestors(clock, 2), gate, date), "missing early vector gate")
            require(gate_by(ancestors(clock, 2), "c1", 0), "missing early c1 ancestor")
            require(gate_by(ancestors(clock, 3), "c1", 1), "missing late c1 ancestor")
        elif release == 3:
            require(gate_by(ancestors(clock, 3), "c1", 0), "missing late fork gate")
            later.append(clock)
        else:
            require(release == 1, "unexpected broadcast release")
            (gate,) = [
                name[before]
                for before, lag in ordinary[by_name[clock]]
                if before in name and name[before] in load_flow and lag >= 1 and bounds[before] == 0
            ]
            for tick in (2, 3):
                require(gate_by(ancestors(clock, tick), gate, tick - 1), "missing broadcast root")
            broadcasts[clock] = gate
    broadcast_gates = set(broadcasts.values())
    require(len(broadcast_gates) == len(broadcasts) == 11, "broadcast gates must be distinct")
    require(
        len(later) == 23
        and "c2162" in load_flow
        and not broadcast_gates.intersection(("c1", "c2", "c3", "c24", "c2162", "c28")),
        "vector cohorts do not have distinct resource charges",
    )

    early_alu = {}
    chain_alu = defaultdict(set)
    for engine, clock, guard in tasks:
        if engine != "cumul_alu" or bounds[clock] > 2:
            continue
        if guard is not None and charge[guard] != charge[~guard]:
            continue
        if guard is None:
            require(bounds[clock] >= 1, "unaccounted tick-zero compulsory ALU")
            early_alu[name[clock]] = ancestors(name[clock], 2)
        else:
            chain_alu[name[guard]].add(name[clock])
    for site in (10, 11, 12):
        guard = by_name[f"shift_{site}"]
        require(
            chain_alu.pop(name[guard]) == {f"alu_c{site}_{lane}" for lane in range(8)}
            and by_clock[f"c{site}"] == [("cumul_valu", ~guard)],
            "unexpected early complementary ALU and VALU branches",
        )
    require(not chain_alu, "unexpected extra counted early ALU group")

    address_gates = {}
    independent_fork = []
    for clock, causal in early_alu.items():
        if gate_by(causal, "c1", 0):
            continue
        if gate_by(causal, "c1", 1):
            (gate,) = {
                name[root]
                for root, lag in ordinary[by_name[clock]]
                if root in name and name[root] != "c1" and bounds[root] == 0 and lag >= 1
            }
            require(gate_by(causal, gate, 1), "missing address constant clock")
            address_gates[clock] = gate
        else:
            require(gate_by(causal, "c3", 1), "missing independent c3 fork")
            independent_fork.append(clock)
    values = set(address_gates.values())
    require(
        len(values) == len(address_gates) == 11
        and values - load_flow == {"c28", "c50"}
        and values & broadcast_gates == {"c7115"}
        and not values.intersection(("c1", "c2", "c3"))
        and len(independent_fork) == 6,
        "unexpected early address or fork cohort",
    )
    fork_lanes = len(independent_fork)
    c1_at_one_upper = max(
        24 + 8 * vectors + 3 + addresses + fork_lanes * fork
        for fork in range(2)
        for vectors in range(6 - 2 * fork)
        for addresses in range(6 - 2 * fork - vectors)
    )
    c1_late_prefix_cohorts = [
        (vectors, fork)
        for fork in range(2)
        for vectors in range(7 - 2 * fork)
        if 24 + 8 * vectors + fork_lanes * fork >= 71
    ]
    require(c1_at_one_upper == 67 and c1_late_prefix_cohorts == [(6, 0)], "unexpected delayed LOAD bound")
    require(71 - 8 * 6 > 16, "all three early shift groups must contribute")
    c1_late_tick_three_vectors = 3 + 2
    require(c1_late_tick_three_vectors < 6, "tick three can be saturated after delaying c1")

    # The mandatory c1 spends one of six early LOAD/FLOW slots.
    # Each counted nonchain vector charges a different other slot. Drop each
    # ALU requirement for those efficient gates and every other prerequisite
    # except mandatory LOAD/FLOW gates, then exhaust the leftover slot choices.
    efficient = broadcast_gates | {gate for gate, _ in helpers.values()} | {"c1"}
    alu_requirements = {
        clock: {gate for gate, tick in causal if tick <= 1 and gate in load_flow - efficient}
        for clock, causal in early_alu.items()
    }
    c24_dependent = {clock for clock, causal in early_alu.items() if gate_by(causal, "c24", 1)}
    full_cover = gate_cover(alu_requirements)
    late_c24_cover = gate_cover(
        {clock: gates for clock, gates in alu_requirements.items() if clock not in c24_dependent}
    )
    require(max(row["work_upper"] for row in full_cover[:2]) < 71, "five early vector gates are not forced")
    require(max(row["work_upper"] for row in late_c24_cover) < 71, "c24 late remains open in this gate relaxation")
    require(bounds[by_name["c875"]] == 2, "unexpected c875 release")
    require(not {"c2", "c3"} & efficient, "the postponed fork has an efficient gate")
    required_fork_alu = 71 - late_c24_cover[-1]["work_upper"]
    require(
        required_fork_alu == 2
        and broadcasts["c23"] == "c22"
        and all(bounds[by_name[clock]] == 2 and gate_by(early_alu[clock], "c22", 1) for clock in c24_dependent),
        "missing compulsory c24 and c22 fork",
    )
    return {
        "source_sha256": FRONTIER["SHA"],
        "horizon": 882,
        "tight_terminal_cases": [
            {
                "k": row["charged"],
                "stores_880": row["penultimate_stores"],
                "stores_881": row["final_stores"],
            }
            for row in tight
        ],
        "broadcast_gates": broadcasts,
        "helper_gates": helpers,
        "tick_three_vectors_requiring_c1_at_zero": later,
        "tick_two_address_gates_if_c1_delayed_one_tick": address_gates,
        "independent_c3_fork": independent_fork,
        "c1_at_one_prefix_upper": c1_at_one_upper,
        "c1_delayed_prefix_cohorts": [
            {"nonchain_vectors": vectors, "independent_fork": bool(fork)} for vectors, fork in c1_late_prefix_cohorts
        ],
        "c1_delayed_tick_three_valu_upper": c1_late_tick_three_vectors,
        "alu_gate_requirements": {clock: sorted(gates) for clock, gates in alu_requirements.items()},
        "c24_dependent_alu": sorted(c24_dependent),
        "early_gate_enumeration": full_cover,
        "late_c24_gate_enumeration": late_c24_cover,
        "allowed_early_load_flow_gate_clocks": sorted(efficient),
        "required_load_dates": {"c1": 0, "c24": 1},
        "required_vector_dates": {"c875": 2},
        "additional_clock_upper_bounds": {"c22": 1, "c23": 2},
        "required_c24_fork_alu_at_tick_two": required_fork_alu,
        "postponed_clock_lower_bounds": {"c2": 2, "c3": 3},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    print(json.dumps(clock_audit(read_model(args.source)), indent=2))


if __name__ == "__main__":
    main()
