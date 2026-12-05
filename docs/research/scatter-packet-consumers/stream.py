"""Stream loaded anchor lanes to two restored banks, keeping native child selectors."""

from collections import defaultdict

from route_replay import check


def stream(staged, ssa, extra, groups, prefix, pack):
    after = defaultdict(list, {t: list(bs) for t, bs in prefix.items()})
    before = defaultdict(list)
    physical = {o["id"]: o for o in ssa["ops"]}

    def slot(o):
        sl = physical[o["id"]]["slot"]
        return [sl[0], *map(int, sl[1:])]

    def edits(o, replacement):
        slots = staged[o["cycle"]][o["engine"]]
        old = slot(o)
        check(slots.count(old) == 1, "ambiguous selection source")
        if replacement is None:
            slots.remove(old)
        else:
            slots[slots.index(old)] = replacement

    setup = []
    tree = extra.reg(1)
    banks = [extra.reg(), extra.reg()]
    setup += [{"load": [["const", tree, 4]]}, {"load": [["load", tree, tree]]}]
    for k in range(16):
        setup.append({"flow": [["add_imm", banks[k // 8] + k % 8, tree, 159 + k]]})
    coeff = {}
    for k in (-4, -8):
        s, v = extra.reg(1), extra.reg()
        setup += [{"load": [["const", s, k & 0xFFFFFFFF]]}, {"valu": [["vbroadcast", v, s]]}]
        coeff[k] = v
    until = [-1, -1]
    intervals = sorted(groups, key=lambda group: min(o["cycle"] for o in group[1]))
    before[min(o["cycle"] for o in intervals[0][1])] += setup
    for g, parents, high, target, low in intervals:
        first, last = min(o["cycle"] for o in parents), max(o["cycle"] for o in parents)
        bank = next((j for j in range(2) if until[j] < first), None)
        check(bank is not None, "more live gather packs than backed banks")
        until[bank] = last
        anchor = extra.reg()
        for lane, parent in enumerate(parents):
            ptr = slot(parent)[1] + 3
            after[parent["cycle"]].append({"store": [["store", banks[bank] + lane, ptr]]})
        after[last].append({"load": [["vload", anchor, banks[bank]]]})
        ops = [
            o
            for o in ssa["ssa_ops"]
            if o["source_info"]["group"] == g
            and o["source_info"]["round"] == 7
            and o["source_info"]["phase"] == "tree_access"
        ]
        hs, mid, lo = [o for o in ops if o["opcode"] in ("vselect", "multiply_add")]
        check(slot(hs)[2] == high[0] and slot(lo)[2] == low[0] and slot(lo)[1] == target, "bit source mismatch")
        check(last < hs["cycle"] < lo["cycle"], "anchor readiness")
        before[hs["cycle"]].append({"valu": [["multiply_add", anchor, high[0], coeff[-8], anchor]]})
        edits(hs, None)
        edits(mid, None)
        edits(lo, ["multiply_add", target, low[0], coeff[-4], anchor])
    result = []
    for t, b in enumerate(staged):
        result += before[t]
        if any(b.values()):
            result.append(b)
        result += after[t]
    return pack(result, extra)
