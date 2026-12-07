"""Rebind immediate additions using constants proved on both protected layouts."""

from collections import Counter
from copy import deepcopy
from scripts.research.frame_provenance import Word, bundle_effect, commit, constant, N
from problem import SLOT_LIMITS


def candidates(code, header):
    tree = header
    slab = tree + 2047
    hdr = [16, 2047, 256, 10, tree, slab, slab + 256, slab + 512][:header]
    s = [constant(0)] * N
    mem = [constant(v) for v in hdr] + [Word(origin=i) for i in range(tree, slab + 512)]
    mem[slab : slab + 256] = [constant(0)] * 256
    offers = {}
    for t, b in enumerate(code):
        for i, op in enumerate(b.get("flow", [])):
            if op[0] != "add_imm":
                continue
            _, dest, base, k = op
            folded = s[base].const
            literal = (folded + k) & 0xFFFFFFFF if folded is not None else None
            registers = {j for j, w in enumerate(s) if w.const == (k & 0xFFFFFFFF)}
            offers[t, i] = (literal, registers)
        ev = bundle_effect(b, s, mem, tick=t)
        commit(ev, s, mem)
    return offers


def rebind(code, max_flow, max_load):
    layouts = [candidates(code, n) for n in (7, 8)]
    out = deepcopy(code)
    flow = sum(len(b.get("flow", ())) for b in code)
    load = sum(len(b.get("load", ())) for b in code)
    choices = []
    for (t, i), (v, regs) in layouts[0].items():
        v2, regs2 = layouts[1][t, i]
        sl = code[t]["flow"][i]
        if v is not None and v == v2 and len(code[t].get("load", [])) < SLOT_LIMITS["load"]:
            choices.append((0, t, i, "load", ["const", sl[1], v]))
        both = regs & regs2
        if both and len(code[t].get("alu", [])) < SLOT_LIMITS["alu"]:
            choices.append((1, t, i, "alu", ["+", sl[1], sl[2], min(both)]))
    marked = set()
    for _, t, i, e, slot in sorted(choices):
        if flow <= max_flow:
            break
        if (t, i) in marked or (e == "load" and load >= max_load):
            continue
        out[t].setdefault(e, []).append(slot)
        marked.add((t, i))
        flow -= 1
        load += e == "load"
    for t, i in sorted(marked, reverse=True):
        out[t]["flow"].pop(i)
    return out, {
        "total_add_imm": len(layouts[0]),
        "changed": len(marked),
        "eligible": dict(Counter(q[3] for q in choices)),
        "remaining_flow": flow,
    }
