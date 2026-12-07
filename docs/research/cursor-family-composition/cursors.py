"""Rebase a selected pointer displacement and propagate both load payloads in the term DAG."""

from __future__ import annotations

from collections import defaultdict
from functools import cache
from itertools import product

from semantic_floor import LaneTerms


def match(src, stores):
    """Find a two-hop read carrying an affine pointer and a complemented branch bit."""
    nodes = src.nodes
    const = src.constants
    data = {n: tag for (_op, _args, tag), n in src.index.items()}
    users = defaultdict(set)
    for n, (_, operands) in enumerate(nodes):
        for a in operands:
            users[a].add(n)
    live = set()
    store_operands = {operand for pair in stores for operand in pair}
    todo = list(store_operands)
    while todo:
        node = todo.pop()
        if node not in live:
            live.add(node)
            todo.extend(nodes[node][1])

    def fields(address, expected_consumers):
        if address in store_operands:
            return None
        loads = {n: data[n] for n in users[address] if nodes[n][0] == "load"}
        if users[address] != set(loads) | expected_consumers or len(loads) != 8:
            return None
        if len({site for site, lane in loads.values()}) != 1 or {lane for site, lane in loads.values()} != set(
            range(8)
        ):
            return None
        demanded = list(live.intersection(loads))
        if len(demanded) != 1:
            return None
        field = demanded[0]
        return field, loads[field][1]

    def palette(n):
        op, args = nodes[n]
        return n in const or (op == "select" and palette(args[1]) and palette(args[2]))

    sites = []
    for leaf, (op, args) in enumerate(nodes):
        if op != "multiply_add" or leaf not in live:
            continue
        a, b, s = args
        if const.get(a) == 2:
            parent = b
        elif const.get(b) == 2:
            parent = a
        else:
            continue
        if nodes[s][0] != "select" or nodes[parent][0] != "+":
            continue
        pred, yes, no = nodes[s][1]
        if nodes[no][0] != "-" or nodes[yes][0] != "+":
            continue
        scalar, base = nodes[no][1]
        if const.get(scalar) != 9 or nodes[base][0] != "load" or data[base][1] != 4:
            continue
        if const.get(nodes[base][1][0]) != 0:
            continue
        if not any(x == no and const.get(y) == 0xFFFFFFFF for x, y in (nodes[yes][1], nodes[yes][1][::-1])):
            continue
        kind, bit_args = nodes[pred]
        if kind != "&" or not any(const.get(n) == 1 for n in bit_args):
            continue
        lazy = next((n for n in bit_args if n not in const), None)
        parent_field = fields(parent, {leaf})
        leaf_field = fields(leaf, set())
        if parent_field is None or leaf_field is None or parent_field[1] != 7 or leaf_field[1] != 7:
            continue
        payload = leaf_field[0]
        mix_uses = live.intersection(users[payload])
        if len(mix_uses) != 1:
            continue
        mix = mix_uses.pop()
        if nodes[mix][0] != "^":
            continue
        state = next((n for n in nodes[mix][1] if n != payload), None)
        if state is None or nodes[state][0] != "^":
            continue
        if not any(x == lazy and (const.get(y, 0) & 1) for x, y in (nodes[state][1], nodes[state][1][::-1])):
            continue
        palettes = [n for n in nodes[parent][1] if nodes[n][0] == "select" and palette(n)]
        if len(palettes) != 1:
            continue
        p = palettes[0]
        other = next(n for n in nodes[parent][1] if n != p)
        sites.append((parent, leaf, other, p, state, parent_field[0], leaf_field[0]))
    return sites


def rewrite(src, stores, sites, header, *, parent_lane=6, live_ins=frozenset()):
    if header not in (7, 8) or not 0 <= parent_lane < 8:
        raise ValueError("unrecognized ABI or parent payload lane")
    leaf_lane = 1 - header + 2 * parent_lane
    if not 0 <= leaf_lane < 8:
        raise ValueError("terminal payload outside the loaded vector")
    out = LaneTerms()
    data = {n: tag for (_op, _args, tag), n in src.index.items()}
    parents = {p: (anchor, palette) for p, leaf, anchor, palette, state, payload, child in sites}
    leaves = {leaf: (p, state) for p, leaf, anchor, palette, state, payload, child in sites}
    fields = {
        word: lane
        for p, leaf, anchor, palette, state, payload, child in sites
        for word, lane in ((payload, parent_lane), (child, leaf_lane))
    }
    if len(parents) != len(sites) or len(leaves) != len(sites) or len(fields) != 2 * len(sites):
        raise ValueError("cannot rebase overlapping address families")
    if any(operand in parents or operand in leaves for pair in stores for operand in pair):
        raise ValueError("cannot rebase a direct store operand")

    @cache
    def move_palette(n):
        if n in src.constants:
            return out.literal(src.constants[n] + 7 - parent_lane)
        op, args = src.nodes[n]
        if op != "select":
            raise ValueError("non-constant selector leaf")
        cond, yes, no = args
        return out.select(copy(cond), move_palette(yes), move_palette(no))

    @cache
    def copy(n):
        op, args = src.nodes[n]
        if n in parents:
            anchor, palette = parents[n]
            return out.arithmetic("+", (copy(anchor), move_palette(palette)))
        if n in leaves:
            parent, state = leaves[n]
            digit = out.arithmetic("&", (copy(state), out.literal(1)))
            return out.arithmetic("multiply_add", (out.literal(2), copy(parent), digit))
        if op == "constant":
            return out.literal(src.constants[n])
        operands = tuple(map(copy, args))
        if op == "load":
            issue, lane = data[n]
            return out.term(op, operands, (issue, fields.get(n, lane)))
        if n in live_ins:
            return out.term(op, operands, data[n])
        if op == "select":
            return out.select(*operands)
        return out.arithmetic(op, operands)

    mapped = [(copy(a), copy(b)) for a, b in stores]
    return out, mapped, {copy(n) for n in live_ins}


def candidate_ports(headers, width, radix=2, child_offset=1):
    """Common parent payload positions that admit an in-bounds child per layout."""
    return [
        (k, {b: child_offset - (radix - 1) * b + radix * k for b in headers})
        for k in range(width)
        if all(0 <= child_offset - (radix - 1) * b + radix * k < width for b in headers)
    ]
