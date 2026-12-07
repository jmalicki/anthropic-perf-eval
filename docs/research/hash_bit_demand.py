"""Audit demanded bits of the merged hash in the pinned native 883 SSA export."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

SSA_SHA256 = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"
WORD = (1 << 32) - 1
LANES = 8
C4 = 0xFD7046C5
C5 = 0xB55A4F09
MERGED_ARMS = [(33, 3925396509), (16896, 2899272192)]


@dataclass(frozen=True)
class Lane:
    op: str
    args: tuple
    ssa: dict


def check(condition, message):
    if not condition:
        raise ValueError(message)


def word(value):
    return "literal", value & WORD


def lower_lanes(ssa):
    """Resolve canonical vector-group aliases without scheduling dependencies."""
    ops = ssa["ssa_ops"]
    groups = {int(reg): lanes for reg, lanes in ssa["vector_group_lanes"].items()}
    defs = {int(o["dest"][1:-2]) for o in ops if o["dest"] is not None}
    aliases = {lane: (reg, i) for reg, lanes in groups.items() if reg in defs for i, lane in enumerate(lanes)}
    graph, users, roots = {}, defaultdict(set), set()
    for op in ops:
        name = op["opcode"]
        sources = []
        for source in op["srcs"]:
            if "Imm" in source:
                sources.append([word(source["Imm"])])
                continue
            reg = source["VReg"]["id"]
            if source["VReg"]["width"] == "scalar":
                sources.append([scalar(reg, defs, aliases)])
            elif reg in defs:
                sources.append([(reg, i) for i in range(LANES)])
            else:
                sources.append([scalar(i, defs, aliases) for i in groups[reg]])
        if name in ("vstore", "load", "vload"):
            roots.update(t for source in sources for t in source)
        if op["dest"] is None:
            check(name == "vstore", "unexpected no-destination operation")
            for source in sources:
                for token in source:
                    users[token].add(("store", op["id"]))
            continue
        reg = int(op["dest"][1:-2])
        for i in range(LANES if op["dest"].endswith("_v") else 1):
            if name == "demanded_packet_select":
                tag = sources[-1][0][1]
                check(0 <= tag <= 3, "unsupported packet select")
                if i % 2 != tag % 2:
                    graph[reg, i] = Lane("padding", (), op)
                    continue
                packet = sources[1 + i // 2]
                offset = 6 if tag >= 2 else 0
                parents = sources[0][i], packet[offset], packet[offset + 1]
            else:
                parents = tuple(source[i] if len(source) > 1 else source[0] for source in sources)
            check(all(t in graph or t[0] == "literal" for t in parents), "unknown or non-topological SSA input")
            check(all(t not in graph or graph[t].op != "padding" for t in parents), "demanded packet padding")
            graph[reg, i] = Lane(name, parents, op)
            for token in parents:
                users[token].add((reg, i))
    return graph, users, roots


def scalar(reg, defs, aliases):
    if reg in defs:
        return reg, 0
    return word(0) if reg == 0 else aliases[reg]


def arithmetic(op, args):
    if op in ("const_choice", "vbroadcast"):
        return args[0]
    a, b, *rest = args
    if op == "multiply_add":
        return a * b + rest[0]
    if op in ("+", "add_imm"):
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "^":
        return a ^ b
    if op == "&":
        return a & b
    if op in ("<<", ">>"):
        return 0 if b >= 32 else a << b if op == "<<" else a >> b
    if op == "==":
        return int(a == b)
    if op in ("vselect", "select_choice", "demanded_packet_select"):
        return b if a else rest[0]
    raise ValueError(f"unsupported arithmetic {op}")


def forward_constants(graph):
    values = {}
    for node, lane in graph.items():
        args = [constant(t, values) for t in lane.args]
        if lane.op in ("load", "vload", "padding") or any(v is None for v in args):
            continue
        values[node] = arithmetic(lane.op, args) & WORD
    return values


def constant(token, values):
    return token[1] if token[0] == "literal" else values.get(token)


def ctz(value):
    return (value & -value).bit_length() - 1 if value else 32


def low_mask(width):
    return (1 << min(width, 32)) - 1


def inputs_of(lane, demanded, values):
    op, args = lane.op, lane.args
    if not demanded or op in ("load", "vload", "const_choice", "padding"):
        return (0,) * len(args)
    const = [constant(t, values) for t in args]
    prefix = low_mask(demanded.bit_length())
    if op in ("vbroadcast", "^"):
        return (demanded,) * len(args)
    if op == "&":
        return tuple(demanded if c is None else demanded & c for c in reversed(const))
    if op in ("+", "-", "add_imm"):
        return (prefix, prefix)
    if op in ("*", "multiply_add"):
        a, b = const[:2]
        return (
            prefix if b is None else prefix >> ctz(b),
            prefix if a is None else prefix >> ctz(a),
        ) + ((prefix,) if op == "multiply_add" else ())
    if op in ("<<", ">>"):
        shift = const[1]
        if shift is None:
            return WORD, WORD
        if shift >= 32:
            return 0, 0
        return (demanded >> shift if op == "<<" else (demanded << shift) & WORD), 0
    if op == "==":
        return (WORD, WORD) if demanded & 1 else (0, 0)
    if op in ("vselect", "select_choice", "demanded_packet_select"):
        if const[0] is not None:
            return (0, demanded, 0) if const[0] else (0, 0, demanded)
        return WORD, demanded, demanded
    raise ValueError(f"unsupported demand operation {op}")


def backward_demand(graph, roots, values):
    demanded = defaultdict(int, {n: WORD for n in roots})
    for node, lane in reversed(graph.items()):
        for token, mask in zip(lane.args, inputs_of(lane, demanded[node], values), strict=True):
            demanded[token] |= mask
    return demanded


def known_zero(node, graph, values):
    fixed = constant(node, values)
    if fixed is not None:
        return WORD ^ fixed
    lane = graph[node]
    if lane.op == ">>":
        shift = constant(lane.args[1], values)
        if shift is not None:
            return WORD ^ (WORD >> shift)
    if lane.op == "multiply_add":
        _, multiplier, offset = (constant(t, values) for t in lane.args)
        if multiplier is not None and offset is not None:
            return low_mask(min(ctz(multiplier), ctz(offset)))
    return 0


def hash_sites(graph, users, values):
    for node, lane in graph.items():
        if lane.op != "^" or lane.ssa["source_info"]["phase"] != "hash":
            continue
        if any(t not in graph or graph[t].op != "multiply_add" for t in lane.args):
            continue
        lhs, rhs = (graph[t].args for t in lane.args)
        params = [tuple(constant(t, values) for t in inputs[1:]) for inputs in (lhs, rhs)]
        if lhs[0] != rhs[0] or None in params[0] or None in params[1] or sorted(params) != MERGED_ARMS:
            continue
        (late,) = users[node]
        stage = graph[late]
        check(
            stage.op == "multiply_add"
            and stage.args[0] == node
            and [constant(t, values) for t in stage.args[1:]] == [9, C4],
            "merged hash has unexpected stage-4 consumer",
        )
        shift, fold = sorted(users[late], key=lambda token: graph[token].op)
        check(
            graph[shift].op == ">>"
            and graph[shift].args[0] == late
            and constant(graph[shift].args[1], values) == 16
            and graph[fold].op == "^",
            "unexpected hash fold",
        )
        if set(graph[fold].args) != {late, shift}:
            check(
                lane.ssa["source_info"]["round"] == 15
                and graph[fold].args[0] == late
                and constant(graph[fold].args[1], values) == C5,
                "unexpected hash fold mask",
            )
            (last,) = users[fold]
            check(graph[last].op == "^" and set(graph[last].args) == {fold, shift}, "unexpected final hash fold")
            fold = last
        check(users[shift] == {fold}, "unexpected hash shift consumer")
        yield node, late, shift, fold


def audit(path):
    raw = path.read_bytes()
    check(sha256(raw).hexdigest() == SSA_SHA256, "unknown native SSA archive digest")
    source = json.loads(raw)
    graph, users, roots = lower_lanes(source)
    values = forward_constants(graph)
    demand = backward_demand(graph, roots, values)
    by_id = {op["id"]: op for op in source["ssa_ops"]}

    def use_kind(token):
        ssa = graph[token].ssa if token in graph else by_id[token[1]]
        phase = ssa["source_info"]["phase"]
        return f"{phase}/{ssa['opcode']}"

    rounds, masks, arm_zeroes = defaultdict(Counter), Counter(), Counter()
    sites = list(hash_sites(graph, users, values))
    for join, stage4, shift, fold in sites:
        row = graph[join].ssa["source_info"]["round"]
        rounds[row]["joined_lanes"] += 1
        for use in users[fold]:
            rounds[row][use_kind(use)] += 1
        masks["/".join(hex(demand[t]) for t in (join, stage4, fold))] += 1
        arm_zeroes["/".join(hex(known_zero(t, graph, values)) for t in graph[join].args)] += 1
    check(
        set(rounds) == set(range(16)) and all(r["joined_lanes"] == 256 for r in rounds.values()),
        "incomplete hash-site binding",
    )
    check(len({join[0] for join, *_ in sites}) == 512, "incomplete hash-vector binding")

    narrow_fma = Counter()
    xor_fma = Counter()
    zero_elision, shifts, other_narrow = Counter(), Counter(), Counter()
    for node, lane in graph.items():
        if lane.op == "multiply_add" and node not in values and demand[node] != WORD:
            narrow_fma[hex(demand[node])] += 1
        if lane.op == "^" and demand[node] and any(t in graph and graph[t].op == "multiply_add" for t in lane.args):
            xor_fma[hex(demand[node])] += 1
            if any(demand[node] & ~known_zero(t, graph, values) == 0 for t in lane.args):
                zero_elision[lane.ssa["source_info"]["phase"]] += 1
        if lane.op == ">>" and node not in values:
            key = f">>{constant(lane.args[1], values)}:{hex(demand[node] & ~known_zero(node, graph, values))}"
            shifts[key] += 1
        if node not in values and demand[node] not in (0, WORD):
            phase = lane.ssa["source_info"]["phase"]
            other_narrow[f"{phase}/{lane.op}/{hex(demand[node])}"] += 1
    return {
        "first_round_parity_collision": parity_collision(),
        "ssa_sha256": SSA_SHA256,
        "compiler_revision": source["git_sha"],
        "merged_vectors": 512,
        "lanes_and_fold_consumers_by_round": rounds,
        "join_stage4_fold_demand": masks,
        "branch_known_zero_masks": arm_zeroes,
        "nonconstant_fma_narrow_demand": narrow_fma,
        "fma_to_live_xor_demand": xor_fma,
        "fma_to_live_xor_known_zero_elisions": zero_elision,
        "useful_shift_outputs": shifts,
        "other_narrow_producers": other_narrow,
    }


def parity_collision():
    """Use two legal input Values on the same zero-root tree."""
    rows = []
    for v in (170, 177):
        pre = (4097 * v + 0x7ED55D16) & WORD
        x = pre ^ (pre >> 19)
        masked = x ^ 0xC761C23C
        (a, b), (c, d) = MERGED_ARMS
        joint = ((a * masked + b) ^ (c * masked + d)) & WORD
        stage4 = (9 * joint + C4) & WORD
        rows.append(
            {
                "value": v,
                "middle": joint,
                "middle_low10": joint & 1023,
                "lazy_parity": (stage4 ^ (stage4 >> 16)) & 1,
            }
        )
    check(
        rows[0]["middle_low10"] == rows[1]["middle_low10"] and rows[0]["lazy_parity"] != rows[1]["lazy_parity"],
        "expected parity collision changed",
    )
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    print(json.dumps(audit(parser.parse_args().ssa), indent=2, sort_keys=True))
