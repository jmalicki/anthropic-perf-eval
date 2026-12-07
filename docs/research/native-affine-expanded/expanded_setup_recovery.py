"""Complete the expanded native bound using compulsory setup under the one-FMA budget."""

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import WEIGHT, WEIGHTED_CAPACITY, read_model, require
from prefix import task_list
from threshold_objective import makespan_index

HORIZON = 881


def implication_sources(source):
    """Check the two-literal source clauses that imply a positive presence bit."""
    result = defaultdict(set)
    for row in source.constraints:
        if not row.HasField("bool_or") or row.enforcement_literal:
            continue
        literals = sorted(row.bool_or.literals)
        if len(literals) == 2 and literals[0] < 0 <= literals[1]:
            result[literals[1]].add(~literals[0])
    return result


def old_arms(source, priced):
    arms = {}
    seen = set()
    for row in source.constraints:
        if not row.HasField("exactly_one"):
            continue
        literals = set(row.exactly_one.literals)
        priced_arms = literals & priced
        require(
            not row.enforcement_literal
            and len(row.exactly_one.literals) == len(literals) == 2
            and min(literals) >= 0
            and not (literals & seen)
            and len(priced_arms) == 1
            and all(list(source.variables[lit].domain) == [0, 1] for lit in literals),
            "expected disjoint old/new encoding pairs",
        )
        (new,) = priced_arms
        (old,) = literals - priced_arms
        arms[old] = new
        seen.update(literals)
    require(len(arms) == 124, "unexpected old/new encoding inventory")
    return arms


def source_edges(source):
    """Extract raw nonnegative two-variable precedence lower sides."""
    edges = defaultdict(list)
    for index, row in enumerate(source.constraints):
        if not row.HasField("linear"):
            continue
        terms = row.linear
        if len(terms.vars) != 2 or sorted(terms.coeffs) != [-1, 1] or not terms.domain:
            continue
        lag = terms.domain[0]
        if 0 <= lag < 1 << 50:
            later = terms.vars[list(terms.coeffs).index(1)]
            earlier = terms.vars[list(terms.coeffs).index(-1)]
            edges[later].append((earlier, lag, index, frozenset(row.enforcement_literal)))
    return edges


def tail_path(edges, start, goal, active):
    want = (start, 4)
    path = {(goal, 0): None}
    pending = deque(path)
    while pending and want not in path:
        node, distance = pending.popleft()
        for source, lag, row, guards in edges[node]:
            state = source, min(4, distance + lag)
            if guards <= active and state not in path:
                path[state] = ((node, distance), row, lag)
                pending.append(state)
    if want not in path:
        return None
    result = []
    while path[want] is not None:
        want, row, lag = path[want]
        result.append([row, lag])
    return result


def two_arm_tails(edges, clock, goal, fixed, arms):
    proofs = []
    for arm in sorted(arms):
        path = tail_path(edges, clock, goal, fixed | {arm})
        if path is not None:
            proofs.append({"old": arm, "rows_and_lags": path})
        if len(proofs) == 2:
            return proofs
    raise ValueError(f"could not prove a four-tick tail for clock {clock} under two old arms")


def proof(raw, base, priced_proof):
    def canonical_digest(value):
        return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    require(
        canonical_digest(base) == "e4670d6d59c0e344dec4a54ca09a1c883246f15f697dade2a470968a5a6bd554",
        "base prerequisite changed",
    )
    require(
        canonical_digest(priced_proof) == "e81c28293fe0b03f34fb6f8e3336d9894979a28aae21d4d910bf2ad7516ebf20",
        "pricing prerequisite changed",
    )
    digest = sha256(raw).hexdigest()
    require(base["source_sha256"] == priced_proof["source_sha256"] == digest, "prerequisite source changed")
    require(
        base["candidate_sha256"] == priced_proof["base_candidate_sha256"]
        and base["arithmetic_rhs"] == priced_proof["arithmetic_rhs"],
        "pricing has a different base certificate",
    )
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal = makespan_index(source)
    prefix = base["launch"][-1]
    drain = base["owned_drain"]
    require(
        prefix["width"] == 3
        and prefix["status"] == "OPTIMAL"
        and prefix["source_sha256"] == digest
        and prefix["horizon"] == source.variables[goal].domain[-1]
        and drain["interval"] == [prefix["horizon"] - 3, prefix["horizon"]]
        and source.variables[goal].domain[0] >= 6,
        "unsupported endpoint prerequisite",
    )
    cap = WEIGHTED_CAPACITY
    core = base["core_mass"]
    head_credit = prefix["upper"]
    tail_credit = drain["three_clock_arithmetic_upper"]
    require(
        core + 6 * cap - head_credit - tail_credit - base["unowned_credit"] == base["arithmetic_rhs"],
        "incorrect prerequisite service accounting",
    )
    n_priced = (cap * HORIZON - priced_proof["arithmetic_rhs"]) // 8
    require(
        n_priced == 1 and priced_proof["formula"] == "60*M - 8*sum(447 optional bits) >= 52850",
        "expected at-most-one priced issue at the target",
    )
    priced = set(priced_proof["all_guard_indices"])
    require(len(priced) == len(priced_proof["all_guard_indices"]) == 447, "priced issue count differs")
    arms = old_arms(source, priced)
    implications = implication_sources(source)
    tasks = task_list(source)
    charges = Counter()
    issues_by_guard = defaultdict(list)
    unconditional = {}
    for engine, clock, guard in tasks:
        if engine not in WEIGHT:
            continue
        charges[guard] += WEIGHT[engine]
        issues_by_guard[guard].append((engine, clock))
        if guard is None:
            require(clock not in unconditional, "duplicate unconditional arithmetic clock")
            unconditional[clock] = engine
    balanced = {g for g in charges if g is not None and g >= 0 and charges[g] == charges[~g]}
    require(charges[None] + sum(charges[g] for g in balanced) == core, "original core charge differs")

    groups = {
        guard: predecessors & arms.keys()
        for guard, predecessors in implications.items()
        if guard not in priced
        and guard not in balanced
        and charges[guard] == 8
        and len(predecessors & arms.keys()) >= 2
    }
    require(len(groups) == 2 and sorted(map(len, groups.values())) == [62, 62], "old setup groups changed")
    pairs = {}
    for vector_guard in sorted(groups):
        owners = [guard for guard, parents in implications.items() if vector_guard in parents and charges[guard] == 1]
        require(len(owners) == 1, "old setup lacks one implied scalar producer")
        (scalar_guard,) = owners
        require(scalar_guard not in priced and scalar_guard not in balanced, "setup double counts existing arithmetic")
        pairs[vector_guard] = scalar_guard
    fixed = pairs.keys() | set(pairs.values())
    require(len(fixed) == 4, "setup pairs overlap")
    edges = source_edges(source)

    extra = []
    for vector_guard, scalar_guard in pairs.items():
        [(vector_engine, vector)] = issues_by_guard[vector_guard]
        [(scalar_engine, scalar)] = issues_by_guard[scalar_guard]
        require((scalar_engine, vector_engine) == ("cumul_alu", "cumul_valu"), "unexpected setup resources")
        require(source.variables[scalar].domain[0] >= 0, "scalar setup release may be negative")
        lower_path = [
            (row, source.variables[before].domain[0] + lag)
            for before, lag, row, guards in edges[scalar]
            if guards <= fixed and source.variables[before].domain[0] + lag >= 2
        ]
        order = [row for before, lag, row, guards in edges[vector] if before == scalar and lag >= 1 and guards <= fixed]
        require(lower_path and order, "could not place the setup pair outside the vector launch")
        tail = two_arm_tails(edges, vector, goal, fixed, groups[vector_guard])
        extra.append(
            {
                "scalar_guard": scalar_guard,
                "scalar_clock": scalar,
                "scalar_release_row": lower_path[0][0],
                "vector_guard": vector_guard,
                "vector_clock": vector,
                "scalar_to_vector_row": order[0],
                "number_of_old_consumers": len(groups[vector_guard]),
                "vector_tail_paths": tail,
            }
        )

    unowned_paths = []
    for item in base["unowned"]:
        clock = source.constraints[item["interval"]].interval.start.vars[0]
        require(
            source.variables[clock].name == item["clock"]
            and clock in unconditional
            and WEIGHT[unconditional[clock]] == item["weight"],
            "unsupported unowned drain interval",
        )
        paths = two_arm_tails(edges, clock, goal, fixed, arms)
        unowned_paths.append({"clock": clock, "paths": paths})

    mass = core + sum(charges[guard] for guard in fixed)
    head = head_credit + len(pairs)
    middle = cap * (HORIZON - 6)
    total = head + middle + tail_credit
    require(mass > total, "no contradiction at target")
    return {
        "source_sha256": digest,
        "pricing_candidate_sha256": priced_proof["candidate_sha256"],
        "target": HORIZON,
        "max_priced_issues": n_priced,
        "conditional_setup_pairs": extra,
        "formerly_unowned_tail_paths": unowned_paths,
        "core_lanes": core,
        "extra_compulsory_lanes": mass - core,
        "required_lanes": mass,
        "launch_upper": head,
        "middle_upper": middle,
        "drain_upper": tail_credit,
        "capacity_upper": total,
        "deficit": mass - total,
        "certified_makespan_floor": HORIZON + 1,
    }


def main():
    import gzip

    import expanded_modes
    from expanded_floor import verify_with_exactly_one
    from optimizer import MAX, linear
    from scripts.research.cpsat_schedule_crossover import hint_values

    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, help="write one-row 882 candidate as gzip")
    args = parser.parse_args()
    # Reconstruct the prerequisites and compare them to their source-bound receipts.
    expanded_modes.main()
    raw = read_model(here / "model.pb.gz")
    base = json.loads((here / "proof.json").read_bytes())
    pricing = json.loads((here / "combined-proof.json").read_bytes())
    report = proof(raw, base, pricing)
    require(report == json.loads((here / "setup-recovery.json").read_bytes()), "setup recovery differs")
    candidate = cp_model_pb2.CpModelProto.FromString(raw)
    goal = makespan_index(candidate)
    linear(candidate, "expanded_weighted_core_floor_882", [(goal, 1)], 882, MAX)
    verify_with_exactly_one(candidate, hint_values(candidate))
    data = candidate.SerializeToString(deterministic=True)
    require(
        sha256(data).hexdigest() == "2534e5916335e398bb9a5c4cd462ba976095d0d0e6fe132d2787b21d453b85d8",
        "882 candidate changed",
    )
    if args.export:
        with args.export.open("xb") as handle:
            handle.write(gzip.compress(data, mtime=0))
    print("Source-bound case contradiction checked; M >= 882")


if __name__ == "__main__":
    main()
