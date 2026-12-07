"""Audit D7 address timing and replay a two-bit digit exchange on frozen, straight-line tapes."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import json
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from scripts.public_hash_trace import C5
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.public_d5_d9_cone import PINS, trace


def require(condition, message):
    if not condition:
        raise ValueError(message)


def accesses(tape):
    writes, reads = defaultdict(list), defaultdict(list)
    for pc, bundle in enumerate(tape):
        for engine, slots in bundle.items():
            for idx, slot in enumerate(slots):
                require(
                    engine != "flow" or slot[0] in {"vselect", "select", "add_imm", "pause", "halt"},
                    "expected a straight-line tape",
                )
                for ranges, events in zip(slot_effects(engine, slot), (writes, reads), strict=True):
                    for start, size in ranges:
                        for word in range(start, start + size):
                            events[word].append((pc, engine, idx))
    return writes, reads


def sample(tape, score, seed):
    details, ledger = {}, {}
    trace(tape, score, seed, capture=ledger, observe=lambda **items: details.update(items))
    obs = details["observations"]
    writes, reads = accesses(tape)
    slots = ledger["slots"]
    proposed = {}
    by_group = defaultdict(list)
    for item in range(256):
        _, op, mix_args, mix_inputs, _ = obs[details["heads"][7, item]]
        require(op == "^", "unexpected R7 hash head")
        node = details["reference"][7, item, "node_val"]
        (loaded,) = (src for src, value in zip(mix_inputs, mix_args, strict=True) if value in (node, node ^ C5))
        address = ledger["load_address"][loaded][1]
        _, op, (_, stride, _), (digit, _, anchor), _ = obs[address]
        require(op == "multiply_add" and stride == 4, "unexpected address stride")
        _, op, _, (hi, inner, lo), value = obs[digit]
        require(op == "vselect", "expected outer select")
        _, op, (_, three, two), (also_lo, _, _), _ = obs[inner]
        require(op == "vselect" and (three, two) == (3, 2) and also_lo == lo, "unexpected digit arms")
        for src, round_number in [(hi, 5), (lo, 6)]:
            _, op, (_, arg), _, bit = obs[src]
            path = details["reference"][round_number + 1, item, "idx"]
            require((op, arg) in {("&", 1), ("%", 2)} and bit == (path & 1), "unexpected complemented parity")
        require(value == 2 * obs[hi][4] + obs[lo][4], "invalid digit value")
        _, _, bank_load, _, store, _ = ledger["load_address"][anchor]
        parent = ledger["stores"][store][1]
        require(
            bank_load == "vload" and obs[store][1] == "store" and parent in ledger["load_address"],
            "expected a D5 field transported through a scalar store and vector reload",
        )
        by_group[item // 8].append((anchor[0], hi[0], lo[0], digit[0], address[0]))
        outer_pos = digit[:3]
        outer_pc, engine, _ = outer_pos
        inner_pc = inner[0]
        outer_slot, inner_slot = slots[outer_pos], slots[inner[:3]]
        _, dest, hi_reg, inner_reg, lo_reg = outer_slot
        _, inner_dest, lo_at_inner, _, two_reg = inner_slot
        require(inner_dest == inner_reg and engine == "flow" and lo_reg == lo_at_inner, "register form differs")
        # Check each old word's readers until its next physical overwrite. Old values are read first.
        single_use = True
        two_live = True
        for offset in range(8):
            word = inner_dest + offset
            end = next((pc for pc, _, _ in writes[word] if pc > inner_pc), len(tape))
            users = [pos for pos in reads[word] if inner_pc < pos[0] <= end]
            single_use &= users == [outer_pos]
            two_live &= not any(inner_pc <= pc < outer_pc for pc, _, _ in writes[two_reg + offset])
        candidate = (inner[:3], ["multiply_add", dest, hi_reg, two_reg, lo_reg], single_use, two_live)
        require(proposed.setdefault(outer_pos, candidate) == candidate, "inconsistent group members")

    patched = deepcopy(tape)
    reasons = Counter()
    for (pc, engine, slot), (
        (inner_pc, inner_engine, inner_slot),
        replacement,
        single_use,
        two_live,
    ) in proposed.items():
        if not single_use or not two_live:
            reasons["other inner users" if not single_use else "two overwritten"] += 1
            continue
        _, dest, *sources = replacement
        # Preserve reaching inputs, the old destination, and all consumers.
        # A destination overwrite at tick t changes reads strictly after t.
        earliest, latest = 0, len(tape) - 1
        for offset in range(8):
            for reg in sources:
                earliest = max(earliest, max((t + 1 for t, _, _ in writes[reg + offset] if t < pc), default=0))
                latest = min(latest, next((t for t, _, _ in writes[reg + offset] if t >= pc), latest))
            word = dest + offset
            latest = min(latest, next((t - 1 for t, _, _ in writes[word] if t > pc), latest))
            latest = min(latest, next((t - 1 for t, _, _ in reads[word] if t > pc), latest))
            earliest = max(earliest, max((t + 1 for t, _, _ in writes[word] if t < pc), default=0))
            earliest = max(earliest, max((t for t, _, _ in reads[word] if t <= pc), default=0))
        free_tick = next((t for t in range(latest, earliest - 1, -1) if len(patched[t].get("valu", ())) < 6), None)
        if free_tick is None:
            reasons["VALU full in checked window"] += 1
            continue
        require(slot == inner_slot == 0 and engine == inner_engine == "flow", "expected single FLOW slot")
        del patched[inner_pc]["flow"]
        del patched[pc]["flow"]
        patched[free_tick].setdefault("valu", []).append(replacement)
        reasons["applied"] += 1
    lead = Counter()
    for group in by_group.values():
        anchor, _, lo, _, _ = map(max, zip(*group, strict=True))
        lead[lo - anchor] += 1
    require(sum(reasons.values()) == len(by_group) == 32, "incomplete groups")
    return patched, dict(sorted(lead.items())), dict(reasons)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    results = {}
    for score in [864, 865]:
        source = json.loads((args.cache / f"{score}.kernel.json").read_text())["instrs"]
        require(instruction_digest(source) == PINS[score], "source differs from pinned reference")
        result = []
        for seed in [123, 9241]:
            patched, lead, counts = sample(source, score, seed)
            trace(patched, score, seed)
            result.append(
                dict(
                    seed=seed,
                    latest_low_bit_minus_anchor_ticks=lead,
                    exchange=counts,
                    patched_sha256=instruction_digest(patched),
                    replay_cycles=score,
                )
            )
        require(result[0]["patched_sha256"] == result[1]["patched_sha256"], "patch depends on replay seed")
        results[score] = result
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
