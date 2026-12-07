"""Prove last-writer ownership for the public 861 shifted packet stores."""

import argparse
from collections import Counter, defaultdict
from functools import lru_cache
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import random

from upstream.tests import frozen_problem as machine

from scripts.inspect_schedule import slot_effects
from scripts.public_hash_trace import C0, C1, C2, C3, C4, C5
from scripts.research.frame_provenance import bundle_effect, commit, entry_state
from scripts.research.public_d5_d9_cone import PINS, trace

MASK = (1 << 32) - 1
TWO_BANK = "6965cfe6ea0cfa51921e208c26c8bbc0a79957e97ca70ebc02e03a00f7db9cdd"
CTRL = {"jump", "jump_indirect", "cond_jump", "cond_jump_rel", "halt", "pause"}


def source_of_mix(replay, round_id, item):
    obs = replay["observations"]
    _, opcode, args, parents, _ = obs[replay["heads"][round_id, item]]
    expected = replay["reference"][round_id, item, "node_val"]
    assert opcode == "^"
    (node,) = (p for value, p in zip(args, parents, strict=True) if value in (expected, expected ^ C5))
    return node


def prefix_facts(tape, end):
    scratch, memory = entry_state()
    values = {}
    for pc, bundle in enumerate(tape[:end]):
        effect = bundle_effect(bundle, scratch, memory, tick=pc)
        for engine, slots in bundle.items():
            for issue, slot in enumerate(slots):
                writes, _ = slot_effects(engine, slot)
                for base, width in writes:
                    for lane in range(width):
                        values[pc, engine, issue, lane] = effect.scratch_writes[base + lane]
        commit(effect, scratch, memory)
    return values


def word(k):
    return ("word", k & MASK)


def operation(name, *args):
    if name == "^":
        parts = []
        for arg in args:
            parts.extend(arg[1:] if arg[0] == "^" else [arg])
        return "^", *sorted(parts, key=repr)
    if name in ("&", "|", "+", "*"):
        return name, *sorted(args, key=repr)
    if name == "multiply_add":
        a, b, c = args
        return name, *sorted((a, b), key=repr), c
    return name, *args


def lazy_hash(arg):
    a = operation("multiply_add", arg, word(4097), word(C0))
    b = operation("^", a, operation(">>", a, word(19)), word(C1))
    left = operation("multiply_add", b, word(33), word(C2 + C3))
    right = operation("multiply_add", b, word(16896), word(C2 << 9))
    j = operation("^", left, right)
    t = operation("multiply_add", j, word(9), word(C4))
    return operation("^", t, operation(">>", t, word(16)))


def prove_hash_bits(replay, captured, facts):
    obs = replay["observations"]
    identified = defaultdict(set)
    for node, (label, rnd, item) in captured["branch_bits"].items():
        if label == "branch lazy bit" and rnd in (5, 6):
            identified[rnd, item].add(node)
    proven = {}
    for rnd, item in product((5, 6), range(256)):
        boundary = replay["heads"][rnd, item]

        @lru_cache(maxsize=None)
        def shape(node):
            if node == boundary:
                return ("hash_input",)
            if node is None:
                return word(0)
            k = facts[node].const
            if k is not None:
                return word(k)
            _, opcode, _, operands, _ = obs[node]
            if opcode not in ("^", ">>", "&", "multiply_add"):
                return ("opaque", node)
            return operation(opcode, *(shape(parent) for parent in operands))

        expected = operation("&", lazy_hash(("hash_input",)), word(1))
        (bit,) = [node for node in identified[rnd, item] if shape(node) == expected]
        assert bit not in proven
        proven[bit] = rnd, item
    return proven


def extend(cube, bit, inverse):
    if bit in cube:
        return cube if cube[bit] == inverse else None
    return cube | {bit: inverse}


def difference(cube, guard):
    """Partition cube into guarded intersection and disjoint uncovered cubes."""
    partial = cube
    excluded = []
    for bit, required in guard.items():
        if bit in partial:
            if partial[bit] != required:
                return None, [cube]
        else:
            excluded.append(partial | {bit: not required})
            partial = partial | {bit: required}
    return partial, excluded


def prove_home(read, item, d5, round_id, home, stores):
    pending = [{}]
    used = set()
    for ref, alternatives in stores:
        if ref[0] >= read[0]:
            continue
        for address, cube, sources in alternatives:
            lane = home - address
            if not 0 <= lane < len(sources):
                continue
            remainder = []
            for want in pending:
                hit, left = difference(want, cube)
                remainder.extend(left)
                if hit is None:
                    continue
                for b5, b6 in product((0, 1), repeat=2):
                    if hit.get((5, item), b5) != b5 or hit.get((6, item), b6) != b6:
                        continue
                    field = (1 - b5) if round_id == 6 else (4 - b5 + 2 * b6)
                    if sources[lane] != (*d5, field):
                        return None, (read, item, round_id, home, ref, hit, field, sources[lane])
                used.add((ref, lane))
            pending = remainder
        if not pending:
            return used, None
    return None, (read, item, round_id, home, "no reaching writer")


def audit(tape, seed):
    replay, captured = {}, {}
    trace(tape, 861, seed, observe=lambda **kw: replay.update(kw), capture=captured)
    cutoff = next(pc for pc, bundle in enumerate(tape) if any(s[0] in CTRL for s in bundle.get("flow", ())))
    assert cutoff == 772
    assert all(captured["pcs"][i] == i for i in range(cutoff + 1))
    facts = prefix_facts(tape, cutoff)
    bits = prove_hash_bits(replay, captured, facts)
    obs = replay["observations"]

    @lru_cache(maxsize=None)
    def destinations(node):
        if node is None:
            return [(0, {})]
        value = facts[node]
        if value.const is not None:
            return [(value.const, {})]
        _, opcode, _, parents, _ = obs[node]
        if opcode not in ("select", "vselect"):
            assert value.values is not None, node
            if len(value.values) == 1:
                return [(next(iter(value.values)), {})]
            return None
        pred, true, false = parents
        result = []
        flag = bits.get(pred, ("other", pred))
        for arm, sense in ((true, True), (false, False)):
            paths = destinations(arm)
            if paths is None:
                return None
            for address, cube in paths:
                new = extend(cube, flag, sense)
                if new is not None:
                    result.append((address, new))
        return result

    opportunities = []
    for token, entry in obs.items():
        pc, engine, issue, lane = token
        if engine != "store" or lane or pc >= cutoff:
            continue
        _, opcode, _, (ptr, _), _ = entry
        width = 8 if opcode == "vstore" else 1
        values = facts[ptr].values
        assert values
        choices = destinations(ptr)
        sources = tuple(obs[pc, engine, issue, i][3][1] for i in range(width))
        # Unknown leaf values are considered all possibilities, independently.
        if choices is None:
            choices = [
                (a, {("address", token, k): ((i >> k) & 1) != 0 for k in range((len(values) - 1).bit_length())})
                for i, a in enumerate(sorted(values))
            ]
        assert {a for a, _ in choices} <= values
        opportunities.append((token[:3], [(a, cube, sources) for a, cube in choices]))
    reads = []
    for item in range(256):
        d5 = source_of_mix(replay, 5, item)[:3]
        for rnd in (6, 7):
            node = source_of_mix(replay, rnd, item)
            if rnd == 7:
                node = replay["loads"][node][1]
            home, addr, op, lane, _, _ = replay["loads"][node]
            assert op == "vload"
            base = facts[addr].const
            assert base is not None and base + lane == home
            reads.append((node, item, d5, rnd, home))
    report = {}
    for reversed_in_bundle in (False, True):
        ordered = sorted(opportunities, key=lambda x: (-x[0][0], (1 if reversed_in_bundle else -1) * x[0][2]))
        failures = []
        successes = {}
        for read, item, d5, rnd, home in reads:
            used, error = prove_home(read, item, d5, rnd, home, ordered)
            if error is not None:
                failures.append(error)
            else:
                successes[rnd, item] = sorted(used)
        result = dict(
            failures=len(failures),
            owners=Counter(
                (rnd, tape[pc]["store"][issue][0])
                for (rnd, item), used in successes.items()
                for (pc, _, issue), lane in used
            ),
        )
        result["owners"] = {str(k): v for k, v in result["owners"].items()}
        unique = defaultdict(set)
        for (rnd, _), used in successes.items():
            for (pc, engine, issue), _ in used:
                unique[rnd, tape[pc][engine][issue][0]].add((pc, engine, issue))
        result["physical_slots"] = {str(k): len(v) for k, v in unique.items()}
        report["reversed_slots" if reversed_in_bundle else "vendor_slots"] = result
        if reversed_in_bundle:
            report["order_probe"] = next(f for f in failures if len(f) == 8)
        else:
            assert not failures, failures[:1]
            report.update(
                reads=reads,
                success=successes,
                stores=opportunities,
                bits=bits,
                cutoff=cutoff,
                observations=obs,
                facts=facts,
            )
    return report


def store_roles(report):
    roles = {}
    for key, events in report["success"].items():
        for ref, _ in events:
            if roles.setdefault(ref, key) != key:
                raise ValueError("conflicting store role")
    return roles


def store_certificate(tape, report):
    homes = {(rnd, item): home for _, item, _, rnd, home in report["reads"]}
    row = {item: d5 for _, item, d5, _, _ in report["reads"]}
    roles = store_roles(report)
    selectors = defaultdict(set)
    banks = set(homes.values())
    unknown_sink_overlaps = set()
    records = []
    for ref, paths in report["stores"]:
        if ref not in roles:
            continue
        rnd, item = roles[ref]
        home = homes[rnd, item]
        srcs = paths[0][2]
        first = srcs[0]
        assert first[:3] == row[item]
        field = first[3]
        op = tape[ref[0]][ref[1]][ref[2]][0]
        if op == "vstore":
            assert field in ({0} if rnd == 6 else {3, 5})
            for lane in range(2 if field in (0, 5) else 4):
                assert srcs[lane] == (*row[item], field + lane)
        else:
            assert field in ({0, 1} if rnd == 6 else {3, 4, 5, 6})
        cases = []
        for b5, b6 in product((0, 1), repeat=2):
            selected = [
                a
                for a, cube, _ in paths
                if all(
                    bit in ((5, item), (6, item)) and ((b5 if bit[0] == 5 else b6) == value)
                    for bit, value in cube.items()
                )
            ]
            assert len(selected) == 1
            expected = home
            if op == "vstore":
                enabled = rnd == 6 or field == 3 or b6 == 1
                expected = home + b5 - 1
            elif rnd == 6:
                enabled = field == 1 or b5 == 1
            elif field < 5:
                enabled = field == 4 or b5 == 1
            else:
                enabled = b6 == 1 and (field == 6 or b5 == 1)
            if enabled:
                assert selected == [expected], (rnd, item, ref, field, b5, b6, selected, expected)
            else:
                sink = selected[0]
                width = 8 if op == "vstore" else 1
                unknown_sink_overlaps.update(banks.intersection(range(sink, sink + width)))
            cases.append([b5, b6, selected[0], enabled])
        nodes = [report["observations"][(*ref, 0)][3][0]]
        addr_selects = []
        while nodes:
            node = nodes.pop()
            if report["facts"][node].const is not None:
                continue
            _, op, _, (bit, yes, no), _ = report["observations"][node]
            assert op in ("select", "vselect")
            depth, _ = report["bits"][bit]
            selectors[depth].add(node[:3])
            addr_selects.append((node, depth))
            nodes.extend([yes, no])
        records.append(
            dict(
                ref=ref,
                round=rnd,
                item=item,
                source=list(srcs),
                home=home,
                field=field,
                cases=cases,
                predicates=addr_selects,
            )
        )
    return dict(
        bank_word_count=len(banks),
        sink_overlap_count=len(unknown_sink_overlaps),
        address_selects={r: len(sel) for r, sel in selectors.items()},
        read_ranges={
            rnd: [
                min(ref[0] for ref, _, _, r, _ in report["reads"] if r == rnd),
                max(ref[0] for ref, _, _, r, _ in report["reads"] if r == rnd),
            ]
            for rnd in (6, 7)
        },
    ), records


def designed_inputs(tree):
    rng = random.Random(7605)
    targeted = {flags: [] for flags in product((0, 1), repeat=2)}
    while min(map(len, targeted.values())) < 256:
        initial = state = rng.getrandbits(32)
        node = 0
        bits = []
        for rnd in range(7):
            state = machine.myhash(state ^ tree.values[node])
            true_bit = state & 1
            bits.append(1 - true_bit)
            node = 2 * node + 1 + true_bit
        pair = tuple(bits[5:])
        if len(targeted[pair]) < 256:
            targeted[pair].append(initial)
    return targeted


def realize(tape, report):
    roles = store_roles(report)
    routes = {ref: paths for ref, paths in report["stores"] if ref in roles}
    destinations = defaultdict(set)
    bits_at = defaultdict(list)
    for token, meaning in report["bits"].items():
        pc, engine, issue, lane = token
        [(base, width)], _ = slot_effects(engine, tape[pc][engine][issue])
        assert lane < width
        bits_at[pc].append((base + lane, meaning))
    rng = random.Random(12807)
    tree = machine.Tree(10, [rng.getrandbits(32) for _ in range(2047)])
    targeted = designed_inputs(tree)
    read, _, _, home, store, _, _, _ = report["order_probe"]
    observed = {}
    for flags, inputs in targeted.items():

        class Interpreter(machine.Machine):
            def step(self, bundle, core):
                pc = core.pc - 1
                if pc < report["cutoff"]:
                    for issue, (_, addr, _) in enumerate(bundle.get("store", ())):
                        ref = pc, "store", issue
                        if ref in routes:
                            destinations[ref].add(core.scratch[addr])
                if pc == read[0]:
                    observed[flags] = self.mem[home]
                super().step(bundle, core)
                for addr, (rnd, _) in bits_at[pc]:
                    assert core.scratch[addr] == flags[rnd - 5]

        memory = machine.build_mem_image(tree, machine.Input([0] * 256, inputs, 16))
        final = list(machine.reference_kernel2(memory.copy(), {}))[-1]
        actual = Interpreter(memory, tape, machine.DebugInfo({}))
        actual.enable_pause = actual.enable_debug = False
        actual.run()
        values = memory[6]
        assert actual.cycle == 861 and actual.mem[values : values + 256] == final[values : values + 256]

    for ref, paths in routes.items():
        _, item = roles[ref]
        assert all(set(cube) <= {(5, item), (6, item)} for _, cube, _ in paths)
        assert destinations[ref] == {a for a, _, _ in paths}, ref

    # Reverse just the first concrete overlapping bundle and observe the earlier
    # load before any later hash corruption can change the address expressions.
    for flags, inputs in targeted.items():
        memory = machine.build_mem_image(tree, machine.Input([0] * 256, inputs, 16))
        variant = machine.Machine(memory, tape, machine.DebugInfo({}))
        core = variant.cores[0]
        for pc, bundle in enumerate(tape[: read[0]]):
            if pc == store[0]:
                bundle = bundle | {"store": list(reversed(bundle["store"]))}
            variant.step(bundle, core)
        if variant.mem[home] != observed[flags]:
            break
    else:
        raise ValueError("no concrete profile witnesses the reversed store order")
    return dict(designed_profiles=len(targeted), store_domains=len(destinations), wrong_order_detected=True)


def main():
    if not __debug__:
        raise SystemExit("This proof requires Python assertions. Disable optimized mode.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("seed", type=int)
    parser.add_argument("--details", type=Path)
    parser.add_argument("--two-bank", type=Path)
    args = parser.parse_args()
    tape = json.loads(args.public.read_bytes())["instrs"]
    digest = sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
    assert digest == PINS[861]
    report = audit(tape, args.seed)
    summary, records = store_certificate(tape, report)
    result = dict(
        seed=args.seed,
        sha256=digest,
        first_control_pc=report["cutoff"],
        fixed_prefix=summary,
        vendor_slots=report["vendor_slots"],
        reversed_slots=report["reversed_slots"],
        witnesses=realize(tape, report),
    )
    if args.two_bank:
        result["two_bank"] = compare_two_bank(args.two_bank, args.seed)
    print(json.dumps(result), flush=True)
    if args.details:
        args.details.write_text(json.dumps(records, separators=(",", ":")))


def compare_two_bank(path, seed):
    tape = json.loads(path.read_bytes())
    digest = sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
    assert digest == TWO_BANK
    replay = {}
    trace(tape, 912, seed, observe=lambda **kw: replay.update(kw))
    obs = replay["observations"]
    types = defaultdict(set)
    for item in range(256):
        d5, d6, d7 = (source_of_mix(replay, rnd, item) for rnd in (5, 6, 7))
        _, child, _, (_, left, right), _ = obs[d6]
        assert child == "vselect" and (left, right) == ((*d5[:3], 0), (*d5[:3], 1))
        _, final, *_ = replay["loads"][d7]
        _, op, (_, k, _), (_, _, middle), _ = obs[final]
        assert op == "multiply_add" and k == MASK - 3
        _, op, (_, k, _), (_, _, base), _ = obs[middle]
        assert op == "multiply_add" and k == MASK - 7
        _, _, op, _, store, _ = replay["loads"][base]
        assert op == "vload"
        assert obs[store][1] == "store" and obs[store][3][1] == (*d5[:3], 3)
        for kind, token in (
            ("d6_" + obs[d6][1], d6),
            ("r7_fma", final),
            ("r7_fma", middle),
            ("r7_reload", base),
            ("r7_store", store),
        ):
            types[kind].add(token[:3])
    return dict(
        sha256=digest,
        cut={k: len(v) for k, v in types.items()},
        issued=Counter(e for bundle in tape for e, slots in bundle.items() for _ in slots),
    )


if __name__ == "__main__":
    main()
