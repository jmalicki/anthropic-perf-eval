"""Trace the two workload graphs and screen a reusable broadcast-forwarding rewrite."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import WEIGHT, read_model, require
from joint_flow import active, hint_values, replay
from prefix import CAPACITY, task_list
from scripts.lane_role_attribution import classify, run, stored_address_inputs, tabulate

SOURCE_SHA = "befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0"
NATIVE_SHA = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
REFERENCE_SHA = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
SCHEDULE_SHA = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"
OWNERS_SHA = "1beaa4334d2784cacbe7595c611c2e25439eaf0093956b1e4b04ad2d1aa82668"
BASE_PROOF_SHA = "2b4c9b9a73d6ba115771751d44e0c0f1c16d76c69915f20b167beba4e9504e1a"
FLOOR_PROOF_SHA = "0ead6e32f268f9bee5983337a27c79f336ae7ff51d1449b3270f0ab906445f19"
TARGET = 860
SEEDS = (123, 9241)
BINARY = {"^", ">>", "&", "-", "+", "*", "|", "<<", "<", "==", "%", "//"}
ENGINE_CAPACITY = {engine.removeprefix("cumul_"): count for engine, count in CAPACITY.items()}


def load_program(path, expected):
    program = json.loads(read_model(path))["instrs"]
    digest = sha256(json.dumps(program, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    require(digest == expected, "program digest differs")
    return program


def exact_compiler_owners(schedule_path, program):
    raw = schedule_path.read_bytes()
    digest = sha256(raw).hexdigest()
    if digest == OWNERS_SHA:
        archive = json.loads(raw)
        require(
            archive["program_sha256"] == NATIVE_SHA and archive["original_schedule_sha256"] == SCHEDULE_SHA,
            "broadcast owner archive identity differs",
        )
        broadcasts = archive["broadcasts"]
        owners = {(row["cycle"], row["engine"], tuple(row["slot"])): row for row in broadcasts}
        expected = {
            (cycle, "valu", tuple(map(str, slot)))
            for cycle, bundle in enumerate(program)
            for slot in bundle.get("valu", ())
            if slot[0] == "vbroadcast"
        }
        ssa = {row["id"]: row["ssa"] for row in broadcasts}
        require(expected == owners.keys() and len(owners) == len(ssa) == len(broadcasts) == 30, "owner set differs")
        return owners, ssa
    require(digest == SCHEDULE_SHA, "expanded source schedule digest differs")
    schedule = json.loads(raw)
    require(schedule["total_cycles"] == 883 and schedule["total_ops"] == 18355, "wrong compiler record")
    expected = {
        (cycle, engine, tuple(map(str, slot)))
        for cycle, bundle in enumerate(program)
        for engine, slots in bundle.items()
        for slot in slots
    }
    owners = {(row["cycle"], row["engine"], tuple(row["slot"])): row for row in schedule["ops"]}
    require(
        expected == owners.keys()
        and len(owners) == len(schedule["ops"]) == sum(len(s) for b in program for s in b.values()),
        "compiler issue metadata does not map one-to-one to the exact tape",
    )
    ssa = {row["id"]: row for row in schedule["ssa_ops"]}
    return owners, ssa


def slot(graph, node):
    """Return the fixed instruction slot of a concrete lane."""
    info = graph.info[node]
    if info is None:
        return None
    if graph.kind[node] == "store":
        return info[2], "store", info[3], info[5]
    return info[0], info[1], info[2], info[4]


def forwarding(machine, program, owners, ssa):
    """Give each eligible broadcast unlimited scalar liveness and scalar addresses."""
    graph = machine.g
    broadcast_lanes = defaultdict(list)
    for node in machine.arith:
        key = slot(graph, node)
        if key[-1] == "vbroadcast":
            broadcast_lanes[key].append(node)
    by_lane = {node: key for key, nodes in broadcast_lanes.items() for node in nodes}
    users = defaultdict(set)
    for node, predecessors in enumerate(graph.preds):
        for predecessor, _ in predecessors:
            if predecessor in by_lane:
                users[by_lane[predecessor]].add(slot(graph, node))

    candidates, conversions = [], set()
    blocked = Counter()
    for key, nodes in sorted(broadcast_lanes.items()):
        cycle, engine, index, opcode = key
        encoded = program[cycle][engine][index]
        owner = owners[(cycle, engine, tuple(map(str, encoded)))]
        logical = ssa[owner["id"]]
        source_operands = logical["srcs"]
        require(
            len(nodes) == 8
            and logical["opcode"] == opcode == "vbroadcast"
            and logical["engine"] == engine == "valu"
            and len(source_operands) == 1
            and source_operands[0].get("VReg", {}).get("width") == "scalar",
            "broadcast does not map to a single scalar SSA source",
        )
        unsupported = {u for u in users[key] if u is None or u[1] not in ("alu", "valu") or u[3] not in BINARY}
        if unsupported:
            blocked.update({("unclassified" if u is None else f"{u[1]} {u[3]}") for u in unsupported})
            continue
        new = {u for u in users[key] if u[1] == "valu"}
        conversions.update(new)
        candidates.append(
            {
                "source_op": owner["id"],
                "source_scalar_vreg": source_operands[0]["VReg"]["id"],
                "bundle": cycle,
                "slot": index,
                "existing_scalar_users": len(users[key]) - len(new),
                "vector_binary_users": len(new),
            }
        )

    before = machine.issued
    retained = dict(before)
    retained["alu"] += 8 * len(conversions)
    retained["valu"] -= len(conversions) + len(candidates)
    old_lanes = before["alu"] + 8 * before["valu"]
    new_lanes = retained["alu"] + 8 * retained["valu"]
    require(old_lanes - new_lanes == 8 * len(candidates), "forwarding charge must include all replacements")
    max_capacity = TARGET * (ENGINE_CAPACITY["alu"] + 8 * ENGINE_CAPACITY["valu"])
    return {
        "ordinary_broadcasts": len(broadcast_lanes),
        "structurally_eligible_broadcasts": candidates,
        "broadcasts_with_blockers_by_kind": dict(sorted(blocked.items())),
        "unique_converted_valu_users": len(conversions),
        "introduced_alu_issues": 8 * len(conversions),
        "retired_valu_issues": len(conversions) + len(candidates),
        "net_arithmetic_lanes_saved": old_lanes - new_lanes,
        "resulting_issue_counts": retained,
        "optimistic_pooled_lanes": new_lanes,
        "over_860_even_with_perfect_packing": new_lanes - max_capacity,
    }


def graph_budget(source_path, proof_dir, ordinary_counts):
    raw = read_model(source_path)
    require(sha256(raw).hexdigest() == SOURCE_SHA, "expanded model digest differs")
    base_raw = (proof_dir / "proof.json").read_bytes()
    floor_raw = (proof_dir / "setup-recovery.json").read_bytes()
    require(
        sha256(base_raw).hexdigest() == BASE_PROOF_SHA and sha256(floor_raw).hexdigest() == FLOOR_PROOF_SHA,
        "source-bound prerequisite receipt differs",
    )
    base = json.loads(base_raw)
    refined = json.loads(floor_raw)
    require(
        base["source_sha256"] == refined["source_sha256"] == SOURCE_SHA and refined["certified_makespan_floor"] == 882,
        "main's 882 proof differs",
    )
    source = cp_model_pb2.CpModelProto.FromString(raw)
    values = hint_values(source)
    require(
        values[source.objective.vars[0]] == 883 and not replay(source, values)["violations"], "source hint fails replay"
    )
    charges = Counter()
    actual = Counter()
    for engine, _, guard in task_list(source):
        if guard is None or active([guard], values):
            actual[engine.removeprefix("cumul_")] += 1
        if engine in WEIGHT:
            charges[guard] += WEIGHT[engine]
    require(actual == ordinary_counts, "source hint issue counts differ from the expanded physical tape")
    balanced = {g for g in charges if g is not None and g >= 0 and charges[g] == charges[~g]}
    core = charges[None] + sum(charges[g] for g in balanced)
    require(core == base["core_mass"] == 52637 and len(balanced) == 3816, "balanced work differs")
    return {
        "source_sha256": SOURCE_SHA,
        "proved_unrestricted_floor": refined["certified_makespan_floor"],
        "all_mode_compulsory_arithmetic_lanes": core,
        "balanced_mode_groups": len(balanced),
        "replayed_source_hint": 883,
        "replayed_source_hint_issues": dict(sorted(actual.items())),
        "compulsory_charge_at_least_to_change_for_860": core - 60 * TARGET,
    }


def observed(program, seed):
    machine, layout, values = run(program, seed)
    roles, flow = classify(machine, layout, values)
    row = tabulate(machine, roles, flow)
    return machine, {
        "cycles": row["cycles"],
        "issues": row["issued_slots"],
        "arithmetic_lanes": row["arithmetic_lanes"],
        "roles": row["roles"],
        "address_by_round": row["by_round"]["index/address"],
        "stored_address_inputs": stored_address_inputs(machine),
    }


def grouped_work(roles):
    setup_roles = ("tree preprocessing", "constant/setup", "dead")
    return {
        "hash_core": roles.get("hash", 0),
        "hash_repair": roles.get("hash C5 repair", 0),
        "node_xor": roles.get("node xor", 0),
        "parity": roles.get("parity", 0),
        "index_address": roles.get("index/address", 0),
        "broadcast": roles.get("broadcast", 0),
        "route_and_dispatch": roles.get("select/route", 0) + roles.get("dispatch key", 0),
        "setup_preprocessing_dead": sum(roles.get(role, 0) for role in setup_roles),
    }


def compare(rows):
    summaries = []
    for row in rows:
        a, b = (grouped_work(row[arm]["roles"]) for arm in ("ordinary", "reference"))
        old, new = row["ordinary"], row["reference"]
        require(
            sum(a.values()) == old["arithmetic_lanes"] and sum(b.values()) == new["arithmetic_lanes"],
            "grouped role partition lost arithmetic",
        )
        delta = {role: b[role] - a[role] for role in a}
        issue_delta = {engine: new["issues"][engine] - n for engine, n in old["issues"].items()}
        net = old["arithmetic_lanes"] - new["arithmetic_lanes"]
        require(sum(delta.values()) == -net, "role changes do not balance total workload")
        necessary = old["arithmetic_lanes"] - 60 * TARGET
        summaries.append(
            {
                "ordinary_work": a,
                "reference_work": b,
                "reference_minus_ordinary_by_role": delta,
                "reference_minus_ordinary_issue_totals": issue_delta,
                "reference_net_lanes_saved": net,
                "ordinary_net_lanes_required_at_860": necessary,
                "minimum_old_arithmetic_operations_removed_with_zero_replacement_charge": (necessary + 7) // 8,
                "ordinary_net_flow_removal_required_at_860": old["issues"]["flow"] - TARGET,
                "reference_pooled_lane_slack_at_860": 60 * TARGET - new["arithmetic_lanes"],
                "reference_target_slack_by_engine": {
                    e: cap * TARGET - new["issues"][e] for e, cap in ENGINE_CAPACITY.items()
                },
            }
        )
    require(summaries[0] == summaries[1], "grouped work or capacity differences changed between seeds")
    return summaries[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("native", type=Path)
    parser.add_argument("schedule", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--proof-dir", type=Path, default=Path("docs/research/native-affine-expanded"))
    args = parser.parse_args()
    native = load_program(args.native, NATIVE_SHA)
    reference = load_program(args.reference, REFERENCE_SHA)
    owners, ssa = exact_compiler_owners(args.schedule, native)
    require(
        all(slot[0] in ("vselect", "add_imm") for bundle in native for slot in bundle.get("flow", ())),
        "broadcast audit requires the frozen straight-line program without scratch observers",
    )
    rows, rewrites = [], []
    for seed in SEEDS:
        machine, first = observed(native, seed)
        rewrites.append(forwarding(machine, native, owners, ssa))
        _, second = observed(reference, seed)
        rows.append({"seed": seed, "ordinary": first, "reference": second})
    require(rewrites[0] == rewrites[1], "broadcast user/cost audit differs between seeds")

    report = {
        "target": TARGET,
        "engine_caps": {e: v * TARGET for e, v in ENGINE_CAPACITY.items()},
        "ordinary_program_sha256": NATIVE_SHA,
        "ordinary_schedule_sha256": SCHEDULE_SHA,
        "reference_program_sha256": REFERENCE_SHA,
        "source_graph": graph_budget(args.source, args.proof_dir, rows[0]["ordinary"]["issues"]),
        "trace": rows,
        "comparison": compare(rows),
        "binary_consumer_broadcast_forwarding": rewrites[0],
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
