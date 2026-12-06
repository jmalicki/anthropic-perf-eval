"""Reconcile the complete native and reference issue ledgers by semantic role."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import random

from scripts import lane_role_attribution as roles


ISSUE_CAPACITY = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
TARGET = 860
WIDTH = 8
SEEDS = (123, 9241)
PINNED = {
    "native": "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b",
    "reference861": "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4",
    "reference864": "3f4cc919d7c5b05d105b5e41ba2ea3502020a03ec1318388a1138718abf2d4f1",
}
DUAL16_SHA = "8ba50f954b5e9a384568285de24574fad4601a3256cc09bc87e82b3fabd2aac4"
HELPER_ROLES = ("broadcast", "constant/setup", "tree preprocessing")
COMMON_ROLES = ("hash", "hash C5 repair", "node xor", "parity")
SHIFTABLE = {"+", "-", "*", "^", "&", "|", "<<", ">>", "<", "=="}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class MeteredTrace(roles.fp.Machine):
    def __init__(self, program, seed):
        random.seed(seed)
        tree = roles.fp.Tree.generate(10)
        inputs = roles.fp.Input.generate(tree, 256, 16)
        mem = roles.fp.build_mem_image(tree, inputs)
        super().__init__(mem, program, roles.fp.DebugInfo({}))
        self.enable_pause = self.enable_debug = False
        self.entry_memory = mem[:]
        self.occupancy = []
        self.binary = 0

    def step(self, instr, core):
        if any(engine != "debug" for engine in instr):
            self.occupancy.append({engine: len(instr.get(engine, ())) for engine in ISSUE_CAPACITY})
            self.binary += sum(slot[0] in SHIFTABLE for slot in instr.get("valu", ()))
        super().step(instr, core)


def ceil_div(n, d):
    return (n + d - 1) // d


def resource_floor(issues, shiftable):
    """Find the exact aggregate engine floor allowing only synchronous VALU shifts."""
    fixed = max(ceil_div(issues[e], width) for e, width in ISSUE_CAPACITY.items())
    for cycle in range(1, fixed + 1):
        if any(issues[engine] > cycle * ISSUE_CAPACITY[engine] for engine in ("flow", "load", "store")):
            continue
        shifts = max(0, issues["valu"] - cycle * ISSUE_CAPACITY["valu"])
        if shifts <= shiftable and issues["alu"] + WIDTH * shifts <= cycle * ISSUE_CAPACITY["alu"]:
            return {"fixed_engine_floor": fixed, "floor_with_binary_valu_to_alu": cycle, "needed_binary_shifts": shifts}
    raise ValueError("resource floor has no feasible binding")


def early_late_occupancy(occupancy):
    arithmetic = [row["alu"] + WIDTH * row["valu"] for row in occupancy]
    saturated = [cycle for cycle, count in enumerate(arithmetic) if count == 60]
    require(saturated, "no fully occupied arithmetic bundle")
    first, last = saturated[0], saturated[-1]
    return {
        "first_full_arithmetic_tick": first,
        "last_full_arithmetic_tick": last,
        "idle_before_first_full": sum(60 - x for x in arithmetic[:first]),
        "idle_between_first_and_last_full": sum(60 - x for x in arithmetic[first : last + 1]),
        "idle_after_last_full": sum(60 - x for x in arithmetic[last + 1 :]),
    }


def trace(program, seed):
    provenance, layout, values = roles.run(program, seed)
    attributed, flow = roles.classify(provenance, layout, values)
    ledger = roles.tabulate(provenance, attributed, flow)
    machine = MeteredTrace(program, seed)
    machine.run()
    require(machine.mem == provenance.mem, "independent provenance and occupancy replays differ")
    slots = ledger["issued_slots"]
    require(len(machine.occupancy) == machine.cycle, "unaccounted executed issue bundles")
    require(
        {e: sum(bundle[e] for bundle in machine.occupancy) for e in ISSUE_CAPACITY} == slots,
        "dynamic issue ledgers disagree",
    )
    return {
        "seed": seed,
        "cycles": machine.cycle,
        "issue_slots": slots,
        "arithmetic_lanes": ledger["arithmetic_lanes"],
        "target_spare_slots": {e: TARGET * cap - slots[e] for e, cap in ISSUE_CAPACITY.items()},
        "target_spare_pooled_lanes": TARGET * 60 - ledger["arithmetic_lanes"],
        "idle_pooled_lanes": machine.cycle * 60 - ledger["arithmetic_lanes"],
        "binary_vector_slots": machine.binary,
        "arithmetic_roles": ledger["roles"],
        "address_lanes_by_round": ledger["by_round"]["index/address"],
        "helper_role_lanes_by_round": {role: ledger["by_round"][role] for role in HELPER_ROLES},
        "helper_role_lanes_by_engine": {role: ledger["by_engine"][role] for role in HELPER_ROLES},
        "flow_slots_by_role": ledger["flow_slots"],
        "protected_words_changed": sum(
            a != b
            for a, b in zip(
                machine.mem[: machine.entry_memory[5]], machine.entry_memory[: machine.entry_memory[5]], strict=True
            )
        ),
        "observed_slack": early_late_occupancy(machine.occupancy),
        "issue_relaxation": resource_floor(slots, machine.binary),
    }


def differences(native, reference):
    nv = native["arithmetic_roles"]
    rv = reference["arithmetic_roles"]
    delta = {role: nv.get(role, 0) - rv.get(role, 0) for role in sorted(nv.keys() | rv.keys())}
    total_gain = native["arithmetic_lanes"] - reference["arithmetic_lanes"]
    require(sum(delta.values()) == total_gain, "unreconciled arithmetic roles")
    addr1, addr2 = native["address_lanes_by_round"], reference["address_lanes_by_round"]
    address = {key: addr1.get(key, 0) - addr2.get(key, 0) for key in sorted(addr1.keys() | addr2.keys(), key=int)}
    usable = {int(key): change for key, change in address.items() if change > 0}
    helpers = sum(delta[role] for role in HELPER_ROLES)
    deficit = -native["target_spare_pooled_lanes"]
    passing = []
    for size in range(len(usable) + 1):
        for picks in combinations(usable, size):
            if helpers + sum(usable[r] for r in picks) >= deficit:
                passing.append(picks)
    smallest = min(map(len, passing), default=None)
    required = sorted(set.intersection(*(set(picks) for picks in passing))) if passing else []
    idle_change = native["idle_pooled_lanes"] - reference["idle_pooled_lanes"]
    ticks = native["cycles"] - reference["cycles"]
    require(total_gain + idle_change == 60 * ticks, "unreconciled cycle difference")
    return {
        "calendar_delta": ticks,
        "less_executed_work": total_gain,
        "less_idle_capacity": idle_change,
        "role_delta": delta,
        "common_hash_mix_parity_delta": sum(delta[r] for r in COMMON_ROLES),
        "address_delta_by_round": address,
        "helper_closure_delta": helpers,
        "address_and_helper_gain": sum(address.values()) + helpers,
        "address_plus_helpers_net_target_margin": sum(address.values()) + helpers - deficit,
        "minimum_round_count_under_role_credit": smallest,
        "all_minimum_round_sets_under_role_credit": [
            {"rounds": picks, "net_target_margin": helpers + sum(usable[r] for r in picks) - deficit}
            for picks in passing
            if len(picks) == smallest
        ],
        "rounds_required_in_every_passing_role_subset": required,
        "other_engine_delta": {
            e: native["issue_slots"][e] - reference["issue_slots"][e] for e in ("load", "store", "flow")
        },
    }


def program(path, digest):
    raw = path.read_bytes()
    parsed = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    tape = parsed["instrs"] if isinstance(parsed, dict) else parsed
    require(
        sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest() == digest, "unexpected instruction digest"
    )
    return tape


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for label in PINNED:
        parser.add_argument(label, type=Path)
    parser.add_argument("--dual16", type=Path)
    args = parser.parse_args()
    sources = dict(PINNED)
    if args.dual16:
        sources["dual16"] = DUAL16_SHA
    samples = {}
    for label, digest in sources.items():
        tape = program(getattr(args, label), digest)
        samples[label] = [trace(tape, seed) for seed in SEEDS]
    delta = {
        label: [differences(n, r) for n, r in zip(samples["native"], samples[label], strict=True)]
        for label in sources
        if label != "native"
    }
    receipt = {"pinned_sources": sources, "target": TARGET, "samples": samples, "deltas": delta}
    if "dual16" in samples:
        receipt["remaining_dual16_to_861"] = [
            differences(n, r) for n, r in zip(samples["dual16"], samples["reference861"], strict=True)
        ]
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
