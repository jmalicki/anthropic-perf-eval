"""Check screened ALU windows against exact roles and physical 880 scratch edges."""

import argparse
from collections import Counter, defaultdict
from functools import cache
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import read_model, require
from joint_flow import hint_values, replay
from one_tick_retiming import strongest_path, unconditional_arcs
from physical880_lineage import (
    DONOR_TAPE_SHA,
    HERE,
    NATIVE_TAPE_SHA,
    SOURCE_SHA,
    bind_source_slots,
    load_tape,
    shifted_role,
    trace,
)
from scripts.kernel_lift import CAP, KOp, scratch_edges
from scripts.research.scratch_order_cut import straight_line_slot_effects
from verification.memory_alias import AliasTerms

KEYS_SHA = "4f5ecaeb0de89fb54b61036336f1599832e9461042ea015a607e4cd9a637e516"
LATE_PAIRS = (11096, 11097, 11768, 11769, 11930, 11993)
LATE_PATH = (11002, 11098, 11633, 11638, 11674, 11770, 11898, 11994, 12026)
EXAMPLES = {"c939", "c5159", "c6095"}


def role_tables(native, donor, layout):
    header = layout.header()
    local = [*header[:4], header[4] + 1, header[5] + 1, header[6] + 1, layout.size + 1]
    roles = [[], []]
    for memory in (header, local):
        terms = AliasTerms()
        for tape, cases in zip((native, donor), roles, strict=True):
            case, _ = trace(tape, terms, memory)
            cases.append(case)
    return tuple(list(zip(*cases, strict=True)) for cases in roles)


def grouped(indices, key):
    result = defaultdict(list)
    for index, role in enumerate(indices):
        result[key(role)].append(index)
    return result


def role_matcher(native, donor, model, clocks, layout):
    native_keys, donor_keys = role_tables(native, donor, layout)
    left = grouped(native_keys, lambda key: key)
    right = grouped(donor_keys, lambda key: key)
    donor_effects = grouped(donor_keys, lambda key: tuple(role[:3] for role in key))
    by_name = {model.variables[clock].name: slot for slot, clock in enumerate(clocks)}
    require(len(by_name) == len(clocks), "source physical slots do not have unique clocks")

    def native_slots(op):
        vector = by_name.get(f"c{op}")
        if vector is not None:
            return (vector,)
        lanes = tuple(by_name.get(f"alu_c{op}_{lane}") for lane in range(8))
        return () if None in lanes else lanes

    @cache
    def match(op):
        slots = native_slots(op)
        roles = [native_keys[slot] for slot in slots]
        unique = bool(roles) and all(len(left[role]) == 1 for role in roles)
        if unique and all(len(right.get(role, ())) == 1 for role in roles):
            indices = tuple(right[role][0] for role in roles)
            if len(set(indices)) == len(slots):
                return donor[indices[0]][1], indices
        if unique and len(slots) == 1 and native[slots[0]][1] == "valu":
            alternatives = shifted_role(roles[0])
            matching = [right.get(role, ()) for role in alternatives]
            if len(matching) == 8 and all(len(items) == 1 for items in matching):
                indices = tuple(items[0] for items in matching)
                if len(set(indices)) == 8:
                    return "alu", indices
        return "missing", ()

    def late_evidence(op):
        (slot,) = native_slots(op)
        key = native_keys[slot]
        alternatives = shifted_role(key) if native[slot][1] == "valu" else ()
        return {
            "native_slot": native[slot],
            "original_role_occurrences": len(left[key]),
            "donor_exact_role_occurrences": len(right.get(key, ())),
            "donor_engine_opcode_effect_occurrences": len(donor_effects.get(tuple(role[:3] for role in key), ())),
            "donor_scalar_lane_occurrences": [len(right.get(role, ())) for role in alternatives],
            "complete_match": match(op)[0],
        }

    return match, native_slots, late_evidence


def physical_raw(tape):
    ops = []
    for index, (tick, engine, slot) in enumerate(tape):
        writes, reads = straight_line_slot_effects(engine, slot)
        ops.append(
            KOp(
                index,
                tick,
                engine,
                list(slot),
                [word for base, width in reads for word in range(base, base + width)],
                [word for base, width in writes for word in range(base, base + width)],
            )
        )
    return scratch_edges(ops)[1]


def date_profile(tape, groups, raw):
    head, first, second, join = groups
    lanes = first + second
    require(len(first) == len(second) == 8 and len(set(lanes)) == 16, "double window reuses a physical slot")
    require(all(tape[i][1] == "alu" for i in lanes), "double window contains a non-ALU issue")
    incoming = sum(any((producer, lane) in raw for producer in head) for lane in lanes)
    outgoing = sum(any((lane, consumer) in raw for consumer in join) for lane in lanes)
    start = max(tape[i][0] for i in head)
    stop = max(tape[i][0] for i in join)
    earliest, latest = min(tape[i][0] for i in lanes), max(tape[i][0] for i in lanes)
    slack = (earliest - start - 1, latest - earliest - 1, stop - latest - 1)
    require(min(slack) >= 0 and sum(slack) == stop - start - 3, "physical window does not replay its timing floor")
    require(len(head) == 1 and incoming == outgoing == 16, "the physical producer or join lost a bundle lane")
    return {
        "dates_by_group": [sorted(Counter(tape[i][0] for i in indices).items()) for indices in groups],
        "span": stop - start,
        "extra_ticks": dict(zip(("before_first_lane", "lane_spread", "after_last_lane"), slack, strict=True)),
        "producer_to_lane_raw": incoming,
        "lane_to_join_raw": outgoing,
    }


def audit(source_path, tape_path, schedule_path, donor_path, window_path):
    source_raw, keys_raw = read_model(source_path), read_model(window_path)
    require(
        sha256(source_raw).hexdigest() == SOURCE_SHA and sha256(keys_raw).hexdigest() == KEYS_SHA,
        "input digest mismatch",
    )
    model = cp_model_pb2.CpModelProto.FromString(source_raw)
    values = hint_values(model)
    require(not replay(model, values)["violations"], "reference incumbent failed replay")
    native, layout = load_tape(tape_path, NATIVE_TAPE_SHA)
    donor, _ = load_tape(donor_path, DONOR_TAPE_SHA)
    require(max(t for t, _, _ in donor) == 879, "different physical donor horizon")
    schedule_raw = read_model(schedule_path)
    source_receipt = json.loads((HERE / "physical880-lineage.json").read_bytes())
    require(
        sha256(schedule_raw).hexdigest() == source_receipt["native_schedule_sha256"],
        "different original scheduler output",
    )
    clocks, _ = bind_source_slots(model, native, json.loads(schedule_raw), values)
    match, native_slots, late_evidence = role_matcher(native, donor, model, clocks, layout)
    native_raw, donor_raw = physical_raw(native), physical_raw(donor)
    occupancy = Counter((day, engine) for day, engine, _ in donor)
    census = Counter()
    examples = {}
    spans = Counter()
    donor_spans = Counter()
    for before, after, a, b in json.loads(keys_raw):
        first, last, lhs, rhs = (model.variables[i].name for i in (before, after, a, b))
        left, right = (int(g.removeprefix("shift_")) for g in (lhs, rhs))
        left_mode, left_slots = match(left)
        right_mode, right_slots = match(right)
        census["+".join(sorted((left_mode, right_mode)))] += 1
        if left_mode != "alu" or right_mode != "alu":
            continue
        producer, join = int(first.removeprefix("c")), int(last.removeprefix("completion_c"))
        groups = (match(producer)[1], left_slots, right_slots, match(join)[1])
        reference = date_profile(native, tuple(native_slots(op) for op in (producer, left, right, join)), native_raw)
        physical = date_profile(donor, groups, donor_raw)
        spans[f"{reference['span']}->{physical['span']}"] += 1
        donor_spans[physical["span"]] += 1
        if first in EXAMPLES:
            lo, hi = (physical["dates_by_group"][i][-1][0] for i in (0, 3))
            examples[first] = {
                "join": last,
                "shift_bits": [lhs, rhs],
                "native": reference,
                "physical880": physical,
                "alu_slots_used": [[t, occupancy[t, "alu"]] for t in range(lo, hi + 1)],
            }
    require(set(examples) == EXAMPLES and sum(census.values()) == 544, "changed window coverage")
    require(all(occupancy[day, "alu"] <= CAP["alu"] for day, _ in occupancy), "invalid physical ALU calendar")
    indices = {v.name: i for i, v in enumerate(model.variables)}
    path = strongest_path(indices["completion_c1035"], indices["c11002"], unconditional_arcs(model, values))
    return {
        "source_model_sha256": SOURCE_SHA,
        "native_tape_sha256": NATIVE_TAPE_SHA,
        "donor_tape_sha256": DONOR_TAPE_SHA,
        "screened_window_keys_sha256": KEYS_SHA,
        "late_clause_operations": {f"c{i}": late_evidence(i) for i in LATE_PAIRS},
        "late_path_context": {f"c{i}": late_evidence(i) for i in LATE_PATH},
        "screened_window_matches": census,
        "complete_double_windows_with_all_physical_raw_edges": sum(donor_spans.values()),
        "donor_double_span_histogram": donor_spans,
        "reference_to_donor_double_spans": spans,
        "examples": examples,
        "original_upstream_path": {
            "from": "completion_c1035",
            "to": "c11002",
            "lag": sum(edge[2] for edge in path),
            "rows": len(path),
            "path_sha256": sha256(json.dumps(path, separators=(",", ":")).encode()).hexdigest(),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "native-control.pb.gz")
    parser.add_argument("--native-tape", type=Path, required=True)
    parser.add_argument("--native-schedule", type=Path, required=True)
    parser.add_argument("--donor", type=Path, default=HERE.parent / "packed-pooled-880/kernel.json.gz")
    parser.add_argument("--windows", type=Path, default=HERE / "physical880-affine-window-keys.json.gz")
    args = parser.parse_args()
    result = audit(args.source, args.native_tape, args.native_schedule, args.donor, args.windows)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
