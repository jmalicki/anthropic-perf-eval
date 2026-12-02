"""Compare native and warm public D5–D9 arithmetic at physical lane granularity."""

from collections import Counter, defaultdict
import argparse
import hashlib
from itertools import chain
import json
from pathlib import Path

from scripts.public_hash_trace import C5, key
from scripts.research.d5_d9_slot_budget import fixed_cut, hash_input_cut, select, tag, witness
from scripts.research.public_d5_d9_cone import EARLY, PINS, trace
from scripts.research.ssa_slot_cut import IssuedGraph, work

ROUNDS = range(5, 10)
ARITHMETIC = {"alu", "valu"}
SELECT = {"select", "vselect"}
NATIVE = "a2dafe685aac9375ad7bbeef3dea19a38e805c0ea48afe1f9b99ae7940694a2e"
NATIVE_CYCLES = 1041
NATIVE_PREHASH = 5173


def arithmetic(tokens):
    return {token for token in tokens if token[1] in ARITHMETIC}


def claims(replay, *, charge, stop, all_arms):
    """Walk ordered edges, preserving use role and the logical consumer cell."""
    observations = replay["observations"]
    uses = defaultdict(set)
    mixes = ((cell, start, "mix") for cell, start in replay["heads"].items() if cell[0] in ROUNDS)
    addresses = (((10, item), start, "address") for item, start in replay["addresses"].items())
    for cell, start, role in chain(mixes, addresses):
        stack = [(start, role)]
        seen = set()
        while stack:
            token, role = stack.pop()
            if token is None or token in stop or (token, role) in seen:
                continue
            if charge is not None and token[:3] not in charge:
                continue
            seen.add((token, role))
            uses[token].add((*cell, role))
            _, opcode, args, operands, _ = observations[token]
            if token[1] in {"load", "store"} and len(operands) == 2:
                roles = ("address", role)
            elif opcode in SELECT:
                roles = ("predicate", role, role)
                if not all_arms:
                    j = 1 if args[0] else 2
                    operands, roles = (operands[0], operands[j]), (roles[0], roles[j])
            else:
                roles = (role,) * len(operands)
            stack.extend(zip(operands, roles))
    return uses


def xor_signatures(replay):
    """Distinguish both candidate node XORs and the actual C5 state adapters."""
    ref = replay["reference"]
    tree_start = replay["memory"][4]
    memory = replay["memory"]
    result = defaultdict(list)
    for rnd in range(5, 11):
        for item in range(256):
            idx = ref[rnd, item, "idx"]
            state = ref[rnd, item, "val"]
            node = ref[rnd, item, "node_val"]
            sibling = memory[tree_start + idx + (1 if idx % 2 else -1)]
            patterns = [
                (label, state ^ state_bias, data ^ node_bias)
                for label, data in (("node XOR", node), ("sibling XOR", sibling))
                for state_bias in (0, C5)
                for node_bias in (0, C5)
            ]
            patterns += [
                ("C5 adapter", x, C5) for x in (state, state ^ C5, node, node ^ C5, state ^ node, state ^ node ^ C5)
            ]
            for label, a, b in patterns:
                result[key("^", a, b)].append((label, rnd, item))
    return result


def role_of(token, replay, demanded, expected_xors, source=None):
    _, opcode, args, operands, _ = replay["observations"][token]
    cells = {(rnd, item) for rnd, item, _ in demanded}
    roles = {role for _, _, role in demanded}
    signature = key(opcode, *args)
    if any(name in EARLY and (rnd + 1, item) in cells for name, rnd, item in replay["expected"].get(signature, ())):
        return "parity"
    xors = {label for label, rnd, item in expected_xors.get(signature, ()) if (rnd, item) in cells}
    if len(xors) == 1:
        return xors.pop()
    if opcode in ("+", "-", "^", "|") and len(args) == 2:
        for i in [1] if opcode == "-" else [0, 1]:
            if args[i] == 0 and (operands[i] is None or replay["geometry"][operands[i]]):
                return "lane copy"
    if opcode == "vbroadcast":
        return "broadcast"
    if any(rnd == 10 and replay["addresses"].get(item) == token for rnd, item in cells):
        return "address"
    if source and (source.get("region") or {}).get("kind", "").startswith("index"):
        return "index"
    if "address" in roles:
        return "address"
    if "predicate" in roles:
        return "select predicate"
    return "select data" if opcode in {"+", "-", "multiply_add", "^", "&", "|", ">>", "<<"} else "other"


def summarize(replay, uses, tokens, native=None):
    expected_xors = xor_signatures(replay)
    rows = defaultdict(Counter)
    source_rows = defaultdict(Counter)
    families = {}
    unclaimed = set()
    for token in sorted(tokens):
        source = native.model.ssa[native.owner[token[:3]]] if native else None
        demand = uses.get(token)
        if not demand:
            unclaimed.add(token)
            continue
        family = role_of(token, replay, demand, expected_xors, source)
        families[token] = family
        depth = min(rnd for rnd, _, _ in demand)
        rows[depth][family] += 1
        if native:
            source_rows[tag(native, token[:3])[0]][family] += 1
    if unclaimed:
        rows["unclaimed"]["issued lanes"] = len(unclaimed)
        if native:
            for token in unclaimed:
                source_rows[tag(native, token[:3])[0]]["issued extra lanes"] += 1
    assert sum(sum(row.values()) for row in rows.values()) == len(tokens)
    return dict(rows), dict(source_rows), families


def load_kernel(path, pin=None):
    data = json.loads(path.read_bytes())
    sha = hashlib.sha256(json.dumps(data["instrs"], separators=(",", ":")).encode()).hexdigest()
    if pin is not None and sha != pin:
        raise ValueError(f"incorrect instruction SHA-256 at {path}: {sha}")
    return data, sha


def ports(replay):
    observations = replay["observations"]
    root_values = [observations[replay["heads"][rnd, item]][-1] for rnd in ROUNDS for item in range(256)]
    starts, formats = [], Counter()
    for item in range(256):
        start = replay["addresses"][item]
        _, _, opcode, offset, _, _ = replay["loads"][replay["address_reads"][item]]
        node = observations[start][-1] + offset - replay["memory"][4]
        if node != replay["reference"][10, item, "idx"]:
            raise ValueError(f"wrong normalized D10 address for item {item}")
        starts.append(node)
        formats[f"{opcode}:{offset}"] += 1
    return (root_values, starts), formats


def flow_roles(replay, uses, slot_filter=None):
    """Report hardware FLOW slots by earliest consuming cutpoint."""
    by_slot = defaultdict(set)
    for token, demand in uses.items():
        if token[1] == "flow" and (slot_filter is None or token[:3] in slot_filter):
            by_slot[token[:3]].update(demand)
    result = defaultdict(Counter)
    for slot, demand in by_slot.items():
        rnd = min(rnd for rnd, _, _ in demand)
        roles = "+".join(sorted({role for r, _, role in demand if r == rnd}))
        opcode = replay["observations"][(*slot, 0)][1]
        result[rnd][f"{opcode} to {roles}"] += 1
    return dict(result)


def native_copies(replay, native, uses, families):
    """Verify neutral moves of live fields, with one receipt per physical ALU word."""
    row = defaultdict(Counter)
    for token, family in families.items():
        if family != "lane copy":
            continue
        rnd, _ = tag(native, token[:3])
        _, opcode, args, operands, output = replay["observations"][token]
        assert opcode == "+" and token[1] == "alu" and args.count(0) == 1
        field = operands[1 - args.index(0)]
        assert tag(native, field[:3])[0] == rnd
        _, _, load_opcode, offset, _, _ = replay["loads"][field]
        assert load_opcode == "vload" and replay["observations"][field][-1] == output
        desired = "address" if rnd == 5 else "mix"
        assert any(r == rnd + (2 if rnd == 5 else 1) and role == desired for r, _, role in uses[token])
        row[rnd][offset] += 1
    assert row == {5: dict.fromkeys((4, 5, 6, 7), 256), 7: {6: 256, 7: 256}}
    return dict(row)


def public_packet_routes(replay):
    """Check the data and address chains at the two matching public cutpoints."""
    obs = replay["observations"]
    stats, nodes = Counter(), {}
    d5_slots = {}
    for item in range(256):
        _, opcode, args, operands, _ = obs[replay["heads"][5, item]]
        expected = replay["reference"][5, item, "node_val"]
        assert opcode == "^"
        (node,) = [op for arg, op in zip(args, operands) if arg in (expected, expected ^ C5)]
        d5_slots[item] = node[:3]
    d8_selects = Counter()
    for rnd in (7, 8):
        for item in range(256):
            root = replay["heads"][rnd, item]
            _, opcode, args, operands, _ = obs[root]
            assert opcode == "^"
            raw = replay["reference"][rnd, item, "node_val"]
            (node,) = [op for arg, op in zip(args, operands) if arg in (raw, raw ^ C5)]
            if rnd == 7:
                assert node in replay["loads"]
                nodes[item] = node
                pointer = replay["loads"][node][1]
                assert pointer[1] == "load" and obs[pointer][1] == "vload"
                writer = replay["loads"][pointer][4]
                assert writer[1] == "store"
                source = obs[writer][3][1]
                assert source in replay["loads"] and obs[source][1] == "vload"
                assert source[:3] == d5_slots[item]
                assert obs[source][-1] == obs[pointer][-1]
                assert replay["loads"][source][1] is not None
                stats[f"D7 pointer routed with {obs[writer][1]} and vload"] += 1
            else:
                _, op, _, operands, _ = obs[node]
                assert op == "vselect"
                assert {arm[:3] for arm in operands[1:]} == {nodes[item][:3]}
                assert {arm[3] for arm in operands[1:]} == {0, 1}
                d8_selects[node[:3]] += 1
                stats["D8 child selected from D7 vload lanes 0/1"] += 1
    assert len(d8_selects) == 64 and set(d8_selects.values()) == {4}
    stats["D8 four-item overlapping scratch vselects"] = len(d8_selects)
    return dict(stats)


def native_d10_bindings(native):
    reads = defaultdict(set)
    for (producer, consumer), words in native.scratch.items():
        if tag(native, producer)[0] == tag(native, consumer)[0] == 10:
            reads[producer].update(words)
    items = {}
    for producer, consumer in fixed_cut(native).exports:
        if tag(native, consumer)[0] != 10 or native.slots[consumer][0] != "vload":
            continue
        (address,) = native.scratch[producer, consumer]
        (readout,) = reads[consumer]
        item = native.region(consumer)["group"] * 8 + address - native.slots[producer][1]
        items[item] = (*consumer, readout - native.slots[consumer][1])
    assert items.keys() == set(range(256))
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("--native", type=Path, help="prefix shared by native kernel and SSA captures")
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 123, 9241])
    args = parser.parse_args()

    public, public_sha = load_kernel(args.public, PINS[861])
    native = None
    result = {"public_sha256": public_sha, "runs": []}
    if args.native:
        native_kernel, native_sha = load_kernel(Path(f"{args.native}.kernel.json"), NATIVE)
        ssa_raw = Path(f"{args.native}.ssa.json").read_bytes()
        native = IssuedGraph(native_kernel, json.loads(ssa_raw))
        native_cut = hash_input_cut(native, ROUNDS)
        native_d10 = native_d10_bindings(native)
        result["native_abi_witness"] = witness(native, native_kernel, fixed_cut(native))
        region_slots = select(native, ROUNDS)
        native_tokens = {
            (*slot, lane)
            for slot in native_cut.replacement
            if slot[1] in ARITHMETIC
            for lane in range(8 if slot[1] == "valu" else 1)
        }
        assert len(native_tokens) == work(native_cut.replacement)["arith"] == NATIVE_PREHASH
        result.update(
            native_sha256=native_sha,
            native_ssa_sha256=hashlib.sha256(ssa_raw).hexdigest(),
            native_tagged_prehash_work=work(native_cut.replacement),
        )

    for seed in args.seeds:
        row = {"seed": seed}
        public_replay = {}
        for all_arms in (False, True):
            public_row = trace(
                public["instrs"], 861, seed, observe=lambda **kw: public_replay.update(kw), all_select_arms=all_arms
            )
            use = claims(
                public_replay, charge=None, stop=public_replay["stops"] | public_replay["side"], all_arms=all_arms
            )
            visited = set(use)
            assert visited == public_replay["warm_address"]
            row["public_all_arms" if all_arms else "public"] = {
                "counts": public_row,
                "families": summarize(public_replay, use, arithmetic(visited))[0],
                "flow": flow_roles(public_replay, use),
                "full_width_warm_mix": public_row["warm_mix_only"]["alu"] + 8 * public_row["warm_mix_only"]["valu"],
                "full_width_warm_through_D10": work({t[:3] for t in visited})["arith"],
            }
            if not all_arms:
                row["public"]["packet_routes"] = public_packet_routes(public_replay)

        if native:
            native_replay = {}
            native_row = trace(
                native_kernel["instrs"],
                NATIVE_CYCLES,
                seed,
                observe=lambda **kw: native_replay.update(kw),
                all_select_arms=True,
                d10_bindings=native_d10,
            )
            assert native_row["protected_words_changed"] == 0
            public_ports, public_formats = ports(public_replay)
            native_ports, native_formats = ports(native_replay)
            assert native_ports == public_ports
            native_uses = claims(
                native_replay,
                charge=region_slots | {start[:3] for start in native_replay["addresses"].values()},
                stop=set(),
                all_arms=True,
            )
            assert (
                arithmetic(t for t, demand in native_uses.items() if any(rnd in ROUNDS for rnd, _, _ in demand))
                == native_tokens
            )
            d10_extra = arithmetic(native_uses) - native_tokens
            d10_setup = d10_extra & native_replay["side"]
            d10_families, _, _ = summarize(native_replay, native_uses, d10_extra - d10_setup, native)
            assert d10_families == {10: {"parity": 256, "address": 256}}, d10_families
            assert len(d10_setup) == 17
            d10_setup_ops = Counter(native_replay["observations"][token][1] for token in d10_setup)
            families, produced, assignments = summarize(native_replay, native_uses, native_tokens, native)
            row["native"] = {
                "counts": native_row,
                "families": families,
                "produced_at": produced,
                "flow": flow_roles(native_replay, native_uses, native_cut.replacement),
                "copy_fields": native_copies(native_replay, native, native_uses, assignments),
                "tag_restricted_D10_extension": d10_families[10],
                "tagged_D10_setup_extension": d10_setup_ops,
                "D10_read_formats": native_formats,
            }
            row["public"]["D10_read_formats"] = public_formats
        result["runs"].append(row)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
