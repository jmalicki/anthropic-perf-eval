"""Bound copy coalescing for whole-vector consumers of overlapping packet loads."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from ortools.sat.python import cp_model

from discover import destination, register
from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.research.constant_issue_repair import instruction_digest


def copy_groups(ssa, kernel):
    if len(kernel) != ssa["total_cycles"]:
        raise ValueError("kernel length differs from native schedule")
    # Bind the complete input tape, including work outside the matched groups.
    # Native op IDs follow source order; engine ordering inside a bundle is immaterial here.
    expected = Counter((op["cycle"], op["engine"], tuple(map(str, op["slot"]))) for op in ssa["ops"])
    actual = Counter(
        (tick, engine, tuple(map(str, slot)))
        for tick, bundle in enumerate(kernel)
        for engine, slots in bundle.items()
        for slot in slots
    )
    if expected != actual:
        raise ValueError("kernel instructions differ from the supplied native schedule")
    ops = ssa["ssa_ops"]
    defs = {destination(op): op for op in ops if op.get("dest")}
    groups = {int(k): v for k, v in ssa["vector_group_lanes"].items()}
    owners = {v: (p, i) for p, lanes in groups.items() for i, v in enumerate(lanes)}
    physical = {op["id"]: op for op in ssa["ops"]}
    addresses = {v["id"]: v["address"] for v in ssa["vregs"]}
    for lane, (owner, offset) in owners.items():
        if owner in addresses:
            addresses.setdefault(lane, addresses[owner] + offset)
    if (0, "scalar") in defs or 0 in owners or any(addresses[0] in op["writes"] for op in physical.values()):
        raise ValueError("copy operand must be the immutable zero word")
    windows = {}
    for op in ops:
        if op["opcode"] != "demanded_packet_select":
            continue
        packets = [register(s)[0] for s in op["srcs"][1:-1]]
        encoded = op["srcs"][-1]["Imm"]
        if len(packets) != 4 or encoded not in range(4):
            raise ValueError("unexpected packet select")
        direction = -1 if encoded >= 2 else 1
        order = packets[::direction]
        for i, p in enumerate(order):
            load = defs[p, "vector"]
            if load["opcode"] != "vload" or p in windows:
                raise ValueError("expected unique packet VLOAD")
            slot = ["vload", addresses[p], addresses[register(load["srcs"][0])[0]]]
            if slot not in kernel[load["cycle"]].get("load", []):
                raise ValueError("native packet result differs from the actual machine load")
            if i:
                prev = order[i - 1]
                if addresses[p] != addresses[prev] + direction * 2 or load["cycle"] <= defs[prev, "vector"]["cycle"]:
                    raise ValueError("packet does not obey native overlapping load contract")
            windows[p] = (op["id"], i, direction)

    def packed_arm(source):
        r, width = register(source)
        lanes = groups.get(r, [])
        if width != "vector" or len(lanes) != VLEN:
            return None
        arm = []
        for lane in lanes:
            op = defs.get((lane, "scalar"))
            if not op or (op["engine"], op["opcode"]) != ("alu", "+"):
                return None
            args = [register(s) for s in op["srcs"]]
            if (0, "scalar") not in args:
                return None
            args.remove((0, "scalar"))
            raw, kind = args[0]
            if kind != "scalar" or raw not in owners:
                return None
            packet, field = owners[raw]
            if packet not in windows:
                return None
            actual = physical[op["id"]]
            expected = ["+", addresses[lane], *(addresses[register(s)[0]] for s in op["srcs"])]
            if (
                actual["cycle"] != op["cycle"]
                or actual["engine"] != "alu"
                or expected not in kernel[op["cycle"]].get("alu", [])
                or [actual["slot"][0], *map(int, actual["slot"][1:])] != expected
            ):
                raise ValueError("copy absent from physical program")
            arm.append((packet, field, op["id"]))
        return arm

    seen = set()
    for op in ops:
        if (op["engine"], op["opcode"]) != ("flow", "select_choice"):
            continue
        arms = [packed_arm(src) for src in op["srcs"][1:]]
        if len(arms) != 2 or any(arm is None for arm in arms):
            continue
        if [p for p, _, _ in arms[0]] != [p for p, _, _ in arms[1]]:
            continue
        # The price assumes simultaneous, distinct whole-vector source operands.
        actual = physical.get(op["id"])
        if not actual or actual["engine"] != "flow" or actual["opcode"] != "vselect":
            raise ValueError("expected the source's actual whole-vector readout")
        machine = [actual["slot"][0], *map(int, actual["slot"][1:])]
        if (
            machine not in kernel[actual["cycle"]].get("flow", [])
            or machine[-2:] != [addresses[register(s)[0]] for s in op["srcs"][1:]]
            or abs(machine[-1] - machine[-2]) < VLEN
        ):
            raise ValueError("invalid physical arm binding")
        ids = [i for arm in arms for _, _, i in arm]
        if len(set(ids)) != len(ids) or seen.intersection(ids):
            raise ValueError("duplicate charged copies")
        seen.update(ids)
        # Normalize window names while retaining the actual order and field of every word.
        names = {}
        pattern = []
        for arm in arms:
            lanes = []
            for p, field, _ in arm:
                window, ordinal, direction = windows[p]
                key = names.setdefault(window, len(names))
                lanes.append((key, ordinal, direction, field))
            pattern.append(tuple(lanes))
        for arm in pattern:
            by_window = defaultdict(list)
            for window, ordinal, _, _ in arm:
                by_window[window].append(ordinal)
            if any(sorted(ordinals) != list(range(4)) for ordinals in by_window.values()):
                raise ValueError("readout must wait for every member of each overlapping window")
        yield tuple(pattern)


def coalescing_limit(pattern, budget, disjoint):
    """Largest number of original loaded words that can directly feed the readout.

    Each window may start anywhere in scratch and issue at independent times.
    Only within-window overwrites and simultaneous result vector geometry remain.
    Other physical lifetimes, ports and all other scalar copies are free.
    """
    model = cp_model.CpModel()
    window_ids = sorted({w for arm in pattern for w, _, _, _ in arm})
    # A window's physical low address is its start; all four loads must fit.
    bases = {w: model.new_int_var(0, SCRATCH_SIZE - VLEN - 6, f"w{w}") for w in window_ids}
    collects = [model.new_int_var(0, SCRATCH_SIZE - VLEN, f"arm{j}") for j in range(len(pattern))]
    if disjoint:
        model.add_no_overlap([model.new_fixed_size_interval_var(x, VLEN, "") for x in collects])
    kept = []
    for out, arm in zip(collects, pattern, strict=True):
        for lane, (w, n, direction, field) in enumerate(arm):
            offset = 2 * n if direction == 1 else 2 * (3 - n)
            word = offset + field
            later_starts = (2 * i if direction == 1 else 2 * (3 - i) for i in range(n + 1, 4))
            if any(start <= word < start + VLEN for start in later_starts):
                continue
            keep = model.new_bool_var("")
            model.add(out + lane == bases[w] + word).only_enforce_if(keep)
            kept.append(keep)
    model.maximize(sum(kept))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status != cp_model.OPTIMAL:
        raise ValueError("coalescing relaxation failed to close")
    return dict(
        geometrically_live=len(kept),
        maximum_coalesced=int(solver.objective_value),
        proven_upper=int(solver.best_objective_bound),
        deterministic_time=solver.response_proto.deterministic_time,
    )


def measure(ssa, kernel, budget=2):
    patterns = Counter(copy_groups(ssa, kernel))
    if not patterns:
        raise ValueError("no matching two-vector readouts")
    copies = removed = alias_removed = 0
    rows = []
    for pattern, count in patterns.items():
        solved = coalescing_limit(pattern, budget, disjoint=True)
        alias_permitted = coalescing_limit(pattern, budget, disjoint=False)
        alias_removed += count * alias_permitted["maximum_coalesced"]
        copies += count * sum(map(len, pattern))
        removed += count * solved["maximum_coalesced"]
        rows.append(dict(groups=count, lanes=pattern, disjoint=solved, overlapping_destinations=alias_permitted))
    pooled = sum(len(b.get("alu", [])) + VLEN * len(b.get("valu", [])) for b in kernel)
    capacity = SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]
    return dict(
        ordered_tape=instruction_digest(kernel),
        cycles=len(kernel),
        groups=sum(patterns.values()),
        emitted_copies=copies,
        maximum_removed=removed,
        copies_remaining_at_least=copies - removed,
        source_lanes=pooled,
        minimum_remaining_lanes=pooled - removed,
        fixed_work_cycle_floor=(pooled - removed + capacity - 1) // capacity,
        allowing_overlapping_destinations=dict(
            maximum_removed=alias_removed, fixed_work_cycle_floor=(pooled - alias_removed + capacity - 1) // capacity
        ),
        patterns=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("kernel", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(measure(json.loads(args.ssa.read_bytes()), json.loads(args.kernel.read_bytes())["instrs"]), indent=2)
    )
