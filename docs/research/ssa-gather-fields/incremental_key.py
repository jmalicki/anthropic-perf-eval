"""Inspect generic rolling-key prerequisites on one digest-pinned native placement.

This does not rewrite SSA or claim a legal whole-kernel schedule. The current
instruction calendar is retained in the placement screen; source timings are
observations, never compiler matching rules.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from packed_placement import Physical, SLOT_LIMITS, WIDTH, discover, first_fit, plans
from verification.ssa_equivalence import Layout, recorded_shape

SSA_SHA = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"
KERNEL_SHA = "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213"
MASK = (1 << 32) - 1
TRUTH = ((0, 0), (0, 1), (1, 0), (1, 1))


def reg(src):
    value = src.get("VReg")
    return None if value is None else (value["id"], value["width"])


def source_twos(physical):
    """Vectors structurally produced as (x == x) + (x == x)."""
    found = []
    for op in physical.ssa.values():
        src = op.get("srcs", [])
        if (
            (op["engine"], op["opcode"]) != ("valu", "+")
            or not (op.get("dest") or "").endswith("_v")
            or len(src) != 2
            or reg(src[0]) != reg(src[1])
        ):
            continue
        inp = reg(src[0])
        if inp is None or inp[1] != "vector" or inp[0] not in physical.defs:
            continue
        same = physical.defs[inp[0]]
        args = same.get("srcs", [])
        if (
            (same["engine"], same["opcode"]) != ("valu", "==")
            or len(args) != 2
            or reg(args[0]) is None
            or reg(args[0]) != reg(args[1])
        ):
            continue
        if op["id"] not in physical.refs:
            continue
        base = physical.vector(op["id"])
        writer = physical.refs[op["id"]]
        if physical.effects[writer][0] == set(range(base, base + WIDTH)):
            found.append((op["id"], base, writer))
    return found


def good(physical, version, tick):
    base, writers = version
    return all(physical.reaches(base + lane, tick) == writer for lane, writer in enumerate(writers))


def equivalent_prefixes(ops, first_id, second_id):
    """Find supported lane-wise SSA expressions equal to 2*first+second.

    Unknown operands and unsupported operations are refused, so an empty
    result does not rule out a different algebraic representation.
    """
    known = {}
    result = []
    for op in ops:
        dest = op.get("dest")
        if dest is None:
            continue
        if op["id"] in (first_id, second_id):
            if not dest.endswith("_v"):
                raise ValueError("key definition is not vector typed")
            table = tuple(pair[0 if op["id"] == first_id else 1] for pair in TRUTH)
        else:
            src = op.get("srcs", [])
            refs = [reg(item) for item in src]
            args = [known.get(value) for value in refs]
            name = op["opcode"]
            engine = op["engine"]
            vector_args = all(ref is not None and ref[1] == "vector" for ref in refs)
            table = None
            if (engine, name) == ("valu", "==") and len(refs) == 2 and refs[0] is not None and refs[0] == refs[1]:
                table = (1,) * 4
            elif (
                (engine, name) == ("valu", "vbroadcast")
                and len(args) == 1
                and refs[0] is not None
                and refs[0][1] == "scalar"
            ):
                table = args[0]
            elif engine == "valu" and vector_args and len(args) == 2 and all(x is not None for x in args):
                if name == "+":
                    table = tuple((a + b) & MASK for a, b in zip(*args, strict=True))
                elif name == "-":
                    table = tuple((a - b) & MASK for a, b in zip(*args, strict=True))
                elif name == "*":
                    table = tuple((a * b) & MASK for a, b in zip(*args, strict=True))
                elif name == "&":
                    table = tuple(a & b for a, b in zip(*args, strict=True))
                elif name == "<<":
                    table = tuple((a << b) & MASK if b < 32 else 0 for a, b in zip(*args, strict=True))
            elif (
                (engine, name) == ("valu", "multiply_add")
                and vector_args
                and len(args) == 3
                and all(x is not None for x in args)
            ):
                table = tuple((a * b + c) & MASK for a, b, c in zip(*args, strict=True))
            elif (
                (engine, name) == ("flow", "vselect")
                and vector_args
                and len(args) == 3
                and all(x is not None for x in args)
            ):
                table = tuple(a if c else b for c, a, b in zip(*args, strict=True))
        if table is not None:
            ident, width = dest[1:].split("_")
            known[(int(ident), "vector" if width == "v" else "scalar")] = table
            if width == "v" and table == (0, 1, 2, 3):
                result.append(op["id"])
    return result


def inspect(physical, candidates):
    twos = source_twos(physical)
    busy = physical.blocked(set())
    counts = Counter({"rolling_key_witness": 0, "no_rolling_key_witness": 0})
    records = []
    for candidate in candidates:
        keys = candidate["key_defs"]
        cover = physical.address_cover(candidate["address_def"], set(keys))
        versions = physical.key_versions(keys, cover)
        latest = min(
            [physical.refs[port["root_xor"]][0] for port in candidate["consumer_ports"]]
            + [physical.refs[port["child_select"]][0] for port in candidate["consumer_ports"]]
        )
        table_ready = 1 + max(physical.refs[w[0]][0] for w in candidate["all_table_word_writers"])
        # Tick t reads the pre-tick source scratch. A partial result is readable
        # strictly after its write. No source instruction is removed in this screen.
        starts = [t for t in range(1, latest) if good(physical, versions[0], t) and good(physical, versions[1], t)]
        finishes = [t for t in range(1, latest) if good(physical, versions[2], t)]
        all_three = any(all(good(physical, version, t) for version in versions) for t in range(table_ready, latest + 1))
        timing = [(a, b) for a in starts for b in finishes if a < b and max(table_ready, b + 1) <= latest]
        source_prefixes = equivalent_prefixes(physical.ssa.values(), keys[0], keys[1])
        available_prefixes = []
        for op in source_prefixes:
            if op not in physical.refs:
                continue
            writer = physical.refs[op]
            base = physical.vector(op)
            if physical.effects[writer][0] != set(range(base, base + WIDTH)):
                continue
            first_live = next(
                (
                    t
                    for t in finishes
                    if max(table_ready, t + 1) <= latest
                    and all(physical.reaches(base + lane, t) == writer for lane in range(WIDTH))
                ),
                None,
            )
            if first_live is not None:
                available_prefixes.append({"op": op, "base": base, "last_bit_tick": first_live, "writer": list(writer)})

        prefix_regs = {
            reg({"VReg": {"id": int(physical.ssa[op]["dest"][1:-2]), "width": "vector"}}) for op in source_prefixes
        }
        two_regs = {(int(physical.ssa[op]["dest"][1:-2]), "vector") for op, _, _ in twos}
        last_op = physical.ssa[keys[2]]
        last_reg = (int(last_op["dest"][1:-2]), "vector")
        full_keys = []
        for op in physical.ssa.values():
            src = op.get("srcs", [])
            if (
                (op["engine"], op["opcode"]) != ("valu", "multiply_add")
                or len(src) != 3
                or not (op.get("dest") or "").endswith("_v")
                or reg(src[2]) != last_reg
            ):
                continue
            a, b = reg(src[0]), reg(src[1])
            if not ((a in prefix_regs and b in two_regs) or (b in prefix_regs and a in two_regs)):
                continue
            if op["id"] not in physical.refs:
                continue
            writer = physical.refs[op["id"]]
            base = physical.vector(op["id"])
            if physical.effects[writer][0] != set(range(base, base + WIDTH)):
                continue
            live = [
                t
                for t in range(table_ready, latest + 1)
                if all(physical.reaches(base + lane, t) == writer for lane in range(WIDTH))
            ]
            if not live:
                continue
            # Run the existing full consumer/scratch checks with this single
            # proved full-key version borrowed at the cut. Its legacy bit
            # inputs are not used by this eligibility probe.
            previous = physical.key_versions
            physical.key_versions = lambda _keys, _cover: [(base, (writer,) * WIDTH)] * 3
            try:
                proposed = list(plans(physical, candidate, Counter()))
            finally:
                physical.key_versions = previous
            safe = [p for p in proposed if writer not in p.removed]
            full_keys.append(
                {
                    "op": op["id"],
                    "base": base,
                    "writer": list(writer),
                    "live_cuts": live,
                    "placed_cuts": [p.cut for p in safe],
                }
            )

        removed = {physical.refs[op] for op in candidate["source_vloads"]}
        removed.update(physical.refs[port["child_select"]] for port in candidate["consumer_ports"])
        address_slots = {physical.refs[op] for op in cover}
        exclusive = all(
            set(physical.users[word, ref]) <= removed | address_slots
            for ref in address_slots
            for word in physical.effects[ref][0]
        )
        if exclusive:
            removed.update(address_slots)

        def free_after_retirement(tick):
            reclaimed = sum(ref[0] == tick and ref[1] == "valu" for ref in removed)
            return len(physical.tape[tick].get("valu", ())) - reclaimed < SLOT_LIMITS["valu"]

        reclaimed_prefix = [t for t in starts if free_after_retirement(t)]
        reclaimed_last = [t for t in finishes if free_after_retirement(t)]
        reclaimed_pair = any(
            a < b and max(table_ready, b + 1) <= latest for a in reclaimed_prefix for b in reclaimed_last
        )
        capacity = [
            (a, b)
            for a, b in timing
            if len(physical.tape[a].get("valu", ())) < SLOT_LIMITS["valu"]
            and len(physical.tape[b].get("valu", ())) < SLOT_LIMITS["valu"]
        ]
        temporal_two = [
            (a, b, op, base)
            for a, b in timing
            for op, base, writer in twos
            if all(physical.reaches(base + lane, a) == writer for lane in range(WIDTH))
            and all(physical.reaches(base + lane, b) == writer for lane in range(WIDTH))
        ]
        scratch_witness = None
        witness = None
        for a, b, two_op, two_base in temporal_two:
            cut = max(table_ready, b + 1)
            occupied = busy[:]
            # The new instructions introduce reads absent from the original
            # source liveness: reserve all their input words conservatively.
            for base, tick in (
                (versions[0][0], a),
                (versions[1][0], a),
                (versions[2][0], b),
                (two_base, a),
                (two_base, b),
            ):
                for lane in range(WIDTH):
                    occupied[base + lane] |= 1 << (4 * tick)
            placed = first_fit(occupied, [("rolling_key", WIDTH, cut)], a)
            if placed is not None:
                bases, _ = placed
                result = {
                    "prefix_tick": a,
                    "last_bit_tick": b,
                    "dispatch_cut": cut,
                    "scratch_base": bases["rolling_key"],
                    "two_op": two_op,
                }
                if scratch_witness is None:
                    scratch_witness = result
                if not capacity:
                    break
                if (a, b) in capacity:
                    witness = result
                    break
        category = "rolling_key_witness" if witness else "no_rolling_key_witness"
        counts[category] += 1
        if not all_three:
            counts["original_keys_not_colive"] += 1
            if witness:
                counts["key_blocked_now_with_candidate"] += 1
        counts["temporal_prerequisite"] += bool(timing)
        counts["first_bit_pair_has_free_valu_slot"] += any(
            len(physical.tape[t].get("valu", ())) < SLOT_LIMITS["valu"] for t in starts
        )
        counts["last_bit_has_free_valu_slot"] += any(
            len(physical.tape[t].get("valu", ())) < SLOT_LIMITS["valu"] for t in finishes
        )
        counts["two_free_valu_slots"] += bool(capacity)
        counts["two_constant_survives"] += bool(temporal_two)
        counts["scratch_possible_ignoring_slots"] += scratch_witness is not None
        counts["source_equivalent_prefix"] += bool(source_prefixes)
        counts["source_prefix_still_live"] += bool(available_prefixes)
        counts["source_full_key_live"] += bool(full_keys)
        counts["source_full_key_scratch_placed"] += any(key["placed_cuts"] for key in full_keys)
        counts["exclusive_address_cover"] += exclusive
        counts["prefix_slot_after_conditional_retirement"] += bool(reclaimed_prefix)
        counts["last_slot_after_conditional_retirement"] += bool(reclaimed_last)
        counts["two_slots_after_conditional_retirement"] += reclaimed_pair
        records.append(
            {
                "annotation": candidate["annotation"],
                "source_all_three_colive": all_three,
                "timing_possible": bool(timing),
                "slots_possible": bool(capacity),
                "two_available": bool(temporal_two),
                "scratch_witness": scratch_witness,
                "source_equivalent_prefix_ops": source_prefixes,
                "source_prefixes_live_at_last_bit": available_prefixes,
                "source_full_keys": full_keys,
                "exclusive_address_cover": exclusive,
                "retirement_two_slots": reclaimed_pair,
                "witness": witness,
            }
        )
    return {
        "source_two_vectors": [{"op": op, "base": base} for op, base, _ in twos],
        "counts": dict(counts),
        "groups": records,
    }


def pair_key(base, a0, a1, a2, b0, b1, b2):
    """Reference and distributed prefix, under 32-bit machine arithmetic."""
    if (
        type(base) is not int
        or not 0 <= base <= MASK
        or any(type(x) is not int or x not in (0, 1) for x in (a0, a1, a2, b0, b1, b2))
    ):
        raise ValueError("expected unsigned base and six Boolean bits")
    a = 4 * a0 + 2 * a1 + a2
    b = 4 * b0 + 2 * b1 + b2
    original = (base + 8 * a + b) & MASK
    prefix = (base + 16 * (2 * a0 + a1) + 2 * (2 * b0 + b1)) & MASK
    return original, (prefix + 8 * a2 + b2) & MASK


def key_target_costs():
    """Count one four-pair fragment; setup and case copies are separate."""
    return {
        "emitted": {"valu": 2, "alu": 28, "pooled": 44},
        # All keys are proved 0..7 and scalar shift constants are resident.
        "boolean_shift_baseline": {"valu": 2, "alu": 12, "pooled": 28},
        # One vector prefix, then seven scalar issues per pair. Shift
        # constants 1, 3, 4, vector 2 and the four case bases are resident.
        "distributed_prefix": {"valu": 1, "alu": 28, "pooled": 36},
        "distributed_existing_prefix": {"valu": 0, "alu": 28, "pooled": 28},
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("ssa", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--verify-receipt", type=Path)
    args = parser.parse_args()
    ssa_raw, kernel_raw = args.ssa.read_bytes(), args.kernel.read_bytes()
    if sha256(ssa_raw).hexdigest() != SSA_SHA or sha256(kernel_raw).hexdigest() != KERNEL_SHA:
        raise ValueError("unexpected source digests")
    source, kernel = json.loads(ssa_raw), json.loads(kernel_raw)
    shape = recorded_shape(source)
    if shape is None:
        raise ValueError("source has no recorded shape")
    by_abi = [discover(source, Layout.from_params(*shape, upstream=flag))["records"] for flag in (False, True)]
    if by_abi[0] != by_abi[1] or len(by_abi[0]) != 64:
        raise ValueError("source candidates differ across ABIs")
    result = inspect(Physical(source, kernel["instrs"]), by_abi[0])
    encoded = json.dumps(
        {"ssa_sha256": SSA_SHA, "kernel_sha256": KERNEL_SHA, "key_target_costs": key_target_costs(), **result},
        sort_keys=True,
        indent=2,
    )
    if args.verify_receipt and args.verify_receipt.read_text() != encoded + "\n":
        raise ValueError("source census differs from receipt")
    print(encoded)


if __name__ == "__main__":
    main()
