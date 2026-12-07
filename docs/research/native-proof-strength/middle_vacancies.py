"""Check source-bound middle vacancies and terminal store counts at H882."""

import argparse
from collections import Counter
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import strengthened_middle_issues
from drain import drain_bound
from endpoint import WEIGHTED_CAPACITY, objective_cap, read_model, require, tighten
from optimizer import MAX, MIN, interior_optional_work, linear, new_var, store_event

HORIZON = 882
BEGIN, END = 3, HORIZON - 3
HERE = Path(__file__).resolve().parent


def staircase(core, capacity, prefix_upper, owner_credit, store_capacity, charged_unit):
    """Enumerate counts permitted by middle work and optimistic store credit."""
    penultimate, final = sorted(owner_credit)
    rows = []
    for count in range(
        (capacity + prefix_upper + sum(owner_credit[t] * store_capacity[t] for t in owner_credit) - core)
        // charged_unit
        + 1
    ):
        drain_required = core + charged_unit * count - capacity - prefix_upper
        for s0, s1 in product(range(store_capacity[penultimate] + 1), range(store_capacity[final] + 1)):
            credit = owner_credit[penultimate] * s0 + owner_credit[final] * s1
            vacancies = credit - drain_required
            if vacancies < 0:
                continue
            rows.append(
                dict(
                    charged=count,
                    penultimate_stores=s0,
                    final_stores=s1,
                    drain_required=drain_required,
                    drain_credit=credit,
                    prefix_required=core + charged_unit * count - capacity - credit,
                    weighted_vacancies_upper=vacancies,
                    valu_vacancies_upper=vacancies // 8,
                    alu_per_middle_tick_lower=max(0, 12 - vacancies),
                )
            )
    return rows


def audit(raw):
    digest = sha256(raw).hexdigest()
    archived = json.loads((HERE / "startup-choice-cut.json").read_text())
    require(archived["source_sha256"] == digest and archived["horizon"] == HORIZON, "source certificate differs")
    prefix = archived["startup"][-1]
    require(
        prefix["source_sha256"] == digest
        and prefix["horizon"] == HORIZON
        and prefix["width"] == BEGIN
        and prefix["status"] == "OPTIMAL"
        and prefix["upper"] == 74,
        "missing optimal three-tick prefix certificate",
    )
    cap = cp_model_pb2.CpModelProto.FromString(raw)
    clock = objective_cap(cap, HORIZON)
    _, _, bounds, ordinary, guarded, conditional = tighten(cap)
    proof = drain_bound(cap, HORIZON, bounds, ordinary, guarded, conditional, include_owner_credits=True)
    core = proof["required_arithmetic_lanes"]
    require(core == archived["core_lanes"] and proof["interval"] == [END, HORIZON], "drain premises differ")

    _, arithmetic, _ = strengthened_middle_issues(raw, HORIZON)
    charged = interior_optional_work(arithmetic, BEGIN, END)
    require(
        sha256(json.dumps(sorted(charged.items())).encode()).hexdigest() == archived["charged_literals_sha256"]
        and len(charged) == archived["charged_literals"]
        and set(charged.values()) == {8},
        "charged options differ from the startup certificate",
    )
    interior = [
        issue
        for issue in arithmetic
        if issue.guard in charged
        and issue.resource in ("cumul_alu", "cumul_valu")
        and BEGIN <= issue.release <= issue.deadline < END
    ]
    require(
        Counter(issue.guard for issue in interior) == Counter({guard: 1 for guard in charged})
        and all(issue.resource == "cumul_valu" for issue in interior),
        "expected one charged middle VALU issue per source literal",
    )
    stores, credits, capacities = {}, {}, {}
    for tick, limit in proof["store_clock_limits"].items():
        t = int(tick)
        stores[t] = sorted(owner for owner, credit in limit["owner_credits"].items() if credit)
        weights = {limit["owner_credits"][i] for i in stores[t]}
        require(len(weights) == 1, "expected uniform positive owner credit per tick")
        credits[t] = weights.pop()
        capacities[t] = limit["store_capacity"]
    require(credits == {880: 8, 881: 24} and set(capacities.values()) == {2}, "unexpected store credit geometry")
    capacity = (END - BEGIN) * WEIGHTED_CAPACITY
    require(capacity == archived["middle_capacity"] and core - prefix["upper"] - capacity == 21, "unexpected deficit")

    width4 = next(
        row
        for line in (HERE / "startup-widths.jsonl").read_text().splitlines()
        if (row := json.loads(line))["width"] == 4
    )
    require(
        width4["source_sha256"] == digest
        and width4["horizon"] == HORIZON
        and width4["status"] == "OPTIMAL"
        and width4["feasible"] == width4["upper"] == prefix["upper"] + WEIGHTED_CAPACITY,
        "missing four-tick launch projection witness",
    )
    report = {
        "source_sha256": digest,
        "horizon": HORIZON,
        "middle": [BEGIN, END],
        "middle_capacity": capacity,
        "compulsory_lanes": core,
        "prefix_upper": prefix["upper"],
        "drain_upper": proof["three_clock_arithmetic_upper"],
        "owner_credit": credits,
        "owner_candidates": {t: len(ids) for t, ids in stores.items()},
        "charged_options": len(charged),
        "charged_bounds_hull": [min(i.release for i in interior), max(i.deadline for i in interior)],
        "launch_projection_width4_lanes": width4["feasible"],
        "cases": staircase(core, capacity, prefix["upper"], credits, capacities, 8),
    }
    return report, clock, stores, charged


def append_staircase(raw, clock, stores, charged):
    """Expose s880 + 3*s881 - K >= 3 under the exact makespan cap event."""
    model = cp_model_pb2.CpModelProto.FromString(raw)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    short = new_var(model, f"middle_vacancies_makespan_le_{HORIZON}", 0, 1, int(hint[clock] <= HORIZON))
    linear(model, "short_for_middle_vacancies", [(clock, 1)], MIN, HORIZON, short)
    linear(model, "long_for_middle_vacancies", [(clock, 1)], HORIZON + 1, MAX, ~short)
    terms = []
    for tick, multiplier in ((880, 1), (881, 3)):
        terms.extend((store_event(model, hint, clock, tick), multiplier) for clock in stores[tick])
    rhs = 3
    for guard in sorted(charged):
        if guard >= 0:
            terms.append((guard, -1))
        else:
            terms.append((~guard, 1))
            rhs += 1
    linear(model, "middle_vacancies_store_staircase", terms, rhs, MAX, short)
    return model


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--write-model", type=Path)
    args = parser.parse_args()
    raw = read_model(args.source)
    report, clock, stores, charged = audit(raw)
    if args.write_model is not None:
        model = append_staircase(raw, clock, stores, charged)
        data = model.SerializeToString(deterministic=True)
        with args.write_model.open("xb") as output:
            output.write(data)
        report["strengthened_model_sha256"] = sha256(data).hexdigest()
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
