"""Exchange startup literal, address and broadcast issue slots to hoist a uniform result."""

import argparse
from collections import defaultdict
from copy import deepcopy
from itertools import combinations
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP
from scripts.research.affine_select_repack import MASK, read_json
from scripts.research.calendar_unit_fma import rewrite
from scripts.research.constant_splat_calendar import operations, paired_constants, scalar_op, source_slots
from scripts.research.frozen_region import straight_line_slot_effects
from scripts.research.physical_operand_sharing import instruction_sha
from scripts.research.pinned_native_hash_rebinding import Versions
from scripts.research.priced_port_materialization import checked_layouts, verified_rewrite, write_window
from scripts.research.scratch_version_layout import scratch_fields
from verification.packet_layout_frame import validate_straight_line_tape


def representatives(values, width):
    result = {}
    for word in range(len(values) - width + 1):
        value = values[word]
        if value is not None and all(v == value for v in values[word : word + width]):
            result.setdefault(value, word)
    return result


def expression(value, bank):
    direct = scalar_op(value, bank)
    if direct:
        return direct
    for left, x in bank.items():
        for right, y in bank.items():
            if right < 32:
                for opcode, result in ((">>", left >> right), ("<<", (left << right) & MASK)):
                    if result == value:
                        return opcode, x, y
    return None


def can_hoist(versions, site, tick, width, horizon):
    return all(write_window(versions, w, site, horizon)[0] <= tick for w in range(site[2][1], site[2][1] + width))


def shadow_prefix(code, versions, destination, stop):
    """Rename whole operands before the old producer into an unobserved initial bank."""
    # Every instruction in the displaced producer bundle reads pre-cycle scratch.
    for engine, slots in code[stop].items():
        for slot in slots:
            _, reads = straight_line_slot_effects(engine, slot)
            if any(word < destination + VLEN and word + width > destination for word, width in reads):
                return None
    for bank in range(SCRATCH_SIZE - VLEN + 1):
        if abs(destination - bank) < VLEN:
            continue
        if any(
            (versions.writes[w] and versions.writes[w][0][0] <= stop) or versions.readers[w, None]
            for w in range(bank, bank + VLEN)
        ):
            continue
        edits = []
        for bundle in code[:stop]:
            for engine, slots in bundle.items():
                for slot in slots:
                    writes, reads = straight_line_slot_effects(engine, slot)
                    for (field, _), (word, width) in zip(scratch_fields(engine, slot), (*writes, *reads), strict=True):
                        if word + width <= destination or word >= destination + VLEN:
                            continue
                        if word < destination or word + width > destination + VLEN:
                            return None
                        edits.append((slot, field))
        for slot, field in edits:
            slot[field] += bank - destination
        return bank
    return None


def address_users(bundle, word, literal):
    for slot in bundle.get("alu", ()):
        if slot[0] in ("+", "-") and slot[3] == word and slot[2] != word:
            yield slot, slot[2], literal if slot[0] == "+" else -literal
        elif slot[0] == "+" and slot[2] == word and slot[3] != word:
            yield slot, slot[3], literal


def exchanges(tape, history, versions, boundary):
    code = tape["instrs"]
    for i, j, k in combinations(range(min(boundary, len(code))), 3):
        for first in code[i].get("load", ()):
            if first[0] != "const":
                continue
            _, word, value = first
            for second in code[j].get("load", ()):
                if second[0] != "const" or not can_hoist(versions, (j, "load", tuple(second)), i, 1, len(code)):
                    continue
                _, moved, literal = second
                vals = history[j].copy()
                vals[word], vals[moved] = None, literal
                restore = expression(value, representatives(vals, 1))
                if not restore:
                    continue
                for flow in code[j].get("flow", ()):
                    known = history[j + 1][flow[1]]
                    if flow[0] != "add_imm" or known is None:
                        continue
                    for alu, operand, immediate in address_users(code[j], word, value):
                        if any(
                            r != (j, "alu", tuple(alu)) and r[0] <= j
                            for r in versions.readers[word, (i, "load", tuple(first))]
                        ):
                            continue
                        for bc in code[k].get("valu", ()):
                            if bc[0] != "vbroadcast" or bc[2] != moved or len(code[j].get("valu", ())) >= CAP["valu"]:
                                continue
                            if can_hoist(versions, (k, "valu", tuple(bc)), j, VLEN, len(code)):
                                yield (
                                    (i, j, k),
                                    bc,
                                    [
                                        (i, "load", first, second),
                                        (j, "load", second, ["const", flow[1], known]),
                                        (j, "flow", flow, ["add_imm", alu[1], operand, immediate]),
                                        (j, "alu", alu, [restore[0], word, *restore[1:]]),
                                        (j, "valu", None, bc),
                                    ],
                                )


def exchange(tape, prices):
    checked_layouts(tape)
    code = tape["instrs"]
    validate_straight_line_tape(code)
    slots = source_slots(tape)
    ops, history, versions = operations(slots), paired_constants(tape), Versions(code)
    windows = sorted((p["start"], p["stop"]) for p in prices if p["resource"] == "arithmetic lanes" and p["weight"] > 0)
    if not windows:
        return tape, {}
    start, end = windows[0]
    goals = [
        s
        for s in slots
        if s[1] == "valu"
        and start <= s[0] < end
        and history[s[0] + 1][s[2][1]] is not None
        and len(set(history[s[0] + 1][s[2][1] : s[2][1] + VLEN])) == 1
    ]
    for (i, j, k), bc, edits in exchanges(tape, history, versions, start):
        values = history[k].copy()
        values[bc[1] : bc[1] + VLEN] = [history[k + 1][bc[1]]] * VLEN
        scalars, vectors = representatives(values, 1), representatives(values, VLEN)
        for goal in goals:
            old, _, slot = goal
            dst = slot[1]
            value = history[old + 1][dst]
            recipe = ("vbroadcast", scalars[value]) if value in scalars else expression(value, vectors)
            if not recipe:
                continue
            bundles = deepcopy(code)
            shadow = None
            if not can_hoist(versions, goal, k, VLEN, len(code)):
                shadow = shadow_prefix(bundles, versions, dst, old)
                if shadow is None:
                    continue
            replacements = edits + [(k, "valu", bc, [recipe[0], dst, *recipe[1:]]), (old, "valu", list(slot), None)]
            if any(before and before not in bundles[tick].get(engine, ()) for tick, engine, before, _ in replacements):
                continue
            for tick, engine, before, after in replacements:
                row = bundles[tick].setdefault(engine, [])
                if before:
                    row.remove(before)
                if after:
                    row.append(after)
            try:
                verified_rewrite(tape, bundles, ops)
            except ValueError:
                continue
            lean, stats = rewrite(bundles, lower_fmas=False)
            return verified_rewrite(tape, lean, ops), {
                "startup": [i, j, k],
                "original": goal,
                "recipe": recipe,
                "shadow": shadow,
                "cleanup": stats,
            }
    return tape, {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("prices", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    parent = read_json(args.kernel)
    result, report = exchange(parent, read_json(args.prices)["prices"])
    with args.out.open("x") as out:
        json.dump(result, out, separators=(",", ":"))
    print(
        json.dumps({"parent": instruction_sha(parent), "result": instruction_sha(result), "exchange": report}, indent=2)
    )


if __name__ == "__main__":
    main()
