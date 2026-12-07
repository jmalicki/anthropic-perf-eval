"""Stream loaded anchor lanes to two restored banks, keeping native child selectors."""

from collections import defaultdict

from route_replay import check
from scripts.inspect_schedule import slot_effects
from problem import SLOT_LIMITS
from scripts.research.scratch_version_layout import ScratchLayout, verify_versions


def stream(
    staged,
    ssa,
    extra,
    groups,
    prefix,
    pack,
    *,
    negative_four=None,
    embed=False,
    bank_pointers=None,
    extend=False,
    bank_offsets=(159, 167),
):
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

    gates = set()
    setup = []
    tree = extra.reg(1)
    banks = [[base + i for i in range(8)] for base in (extra.reg(), extra.reg())]
    if bank_pointers:
        for k, bank in enumerate(banks):
            bank[0] = bank_pointers[bank_offsets[k]]
            for i in range(1, 8):
                setup.append({"flow": [["add_imm", bank[i], bank[0], i]]})
    else:
        setup += [{"load": [["const", tree, 4]]}, {"load": [["load", tree, tree]]}]
        for k in range(16):
            setup.append({"flow": [["add_imm", banks[k // 8][k % 8], tree, bank_offsets[k // 8] + k % 8]]})
    coeff = {}
    if negative_four is not None:
        coeff[-4] = negative_four
        coeff[-8] = extra.reg()
        setup.append({"valu": [["+", coeff[-8], negative_four, negative_four]]})
    else:
        for k in (-4, -8):
            s, v = extra.reg(1), extra.reg()
            setup += [{"load": [["const", s, k & 0xFFFFFFFF]]}, {"valu": [["vbroadcast", v, s]]}]
            coeff[k] = v
    until = [-1, -1]
    intervals = sorted(groups, key=lambda group: min(o["cycle"] for o in group[1]))
    first_load = min(o["cycle"] for o in intervals[0][1])
    for bundle in setup:
        engine, (operation,) = next(iter(bundle.items()))
        if bank_pointers:
            operand = operation[2]
            born = [
                t
                for t, b in enumerate(staged)
                if any(
                    start <= operand < start + width
                    for e, slots in b.items()
                    for v in slots
                    for start, width in slot_effects(e, v)[0]
                )
            ]
            check(len(born) == 1 and born[0] < first_load, "retained address/constant changed versions")
            date = next(
                (i for i in range(born[0] + 1, first_load) if len(staged[i].get(engine, [])) < SLOT_LIMITS[engine]),
                None,
            )
            if date is not None:
                staged[date].setdefault(engine, []).append(operation)
                continue
        before[first_load].append(bundle)
    reservations = []
    for group in intervals:
        first, last = min(o["cycle"] for o in group[1]), max(o["cycle"] for o in group[1])
        available = [j for j in range(2) if until[j] < first]
        check(bool(available), "more live gather packs than backed banks")
        bank = min(available, key=lambda j: until[j]) if embed else available[0]
        reservations.append((group, bank, first, last))
        until[bank] = last
    for index, ((g, parents, high, target, low), bank, first, last) in enumerate(reservations):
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
        next_owner = min((f for _, j, f, _ in reservations[index + 1 :] if j == bank), default=len(staged))
        deadline = min(hs["cycle"], next_owner) - 1
        anchor = extra.reg()
        reload_date = last
        for lane, parent in enumerate(parents):
            ptr = slot(parent)[1] + 3
            tick = parent["cycle"]
            operation = ["store", banks[bank][lane], ptr]
            placed = False
            if embed:
                for date in range(tick + 1, deadline + 1):
                    ports = staged[date].setdefault("store", [])
                    if len(ports) < SLOT_LIMITS["store"]:
                        ports.append(operation)
                        reload_date = max(reload_date, date)
                        placed = True
                        break
                    if any(
                        start <= ptr < start + width
                        for e, slots in staged[date].items()
                        for v in slots
                        for start, width in slot_effects(e, v)[0]
                    ):
                        break
            if not placed:
                after[tick].append({"store": [operation]})
        reload = ["vload", anchor, banks[bank][0]]
        open_load = (
            next(
                (
                    date
                    for date in range(reload_date + 1, deadline + 1)
                    if len(staged[date].get("load", [])) < SLOT_LIMITS["load"]
                ),
                None,
            )
            if embed
            else None
        )
        if open_load is not None:
            staged[open_load].setdefault("load", []).append(reload)
        else:
            after[reload_date].append({"load": [reload]})
        adjustment = ["multiply_add", anchor, high[0], coeff[-8], anchor]
        if embed and len(staged[hs["cycle"]].get("valu", [])) < SLOT_LIMITS["valu"]:
            staged[hs["cycle"]].setdefault("valu", []).append(adjustment)
        elif embed and all(
            start + width <= high[0] or high[0] + 8 <= start
            for date in range(hs["cycle"], mid["cycle"])
            for engine, slots in staged[date].items()
            for instr in slots
            for start, width in slot_effects(engine, instr)[0]
        ):
            edits(mid, adjustment)
            mid = None
        else:
            if bank_pointers and embed:
                zero = extra.reg()
                gate = extra.reg()
                gates.add(gate)
                edits(hs, ["vselect", gate, high[0], coeff[-8], zero])
                edits(mid, ["+", anchor, anchor, gate])
                hs = mid = None
            else:
                before[hs["cycle"]].append({"valu": [adjustment]})
        if hs is not None:
            edits(hs, None)
        if mid is not None:
            edits(mid, None)
        edits(lo, ["multiply_add", target, low[0], coeff[-4], anchor])
    result = []
    for t, b in enumerate(staged):
        result += before[t]
        if any(b.values()):
            result.append(b)
        result += after[t]
    if extend:
        result = extend_bits(result, gates, extra)
    return pack(result, extra)


def extend_bits(code, gates, extra):
    """Keep each original masked high operand alive through its later vector FMA."""
    original_size = extra.next
    layout = ScratchLayout(code, original_size)
    assignment = {root: c.origin for root, c in layout.components.items()}
    changed = set()
    for _, engine, slot, operands in layout.slots:
        if engine == "flow" and slot[0] == "vselect" and slot[1] in gates:
            v = next(version for field, version, _ in operands if field == 2)
            root = layout.root(v)
            if root not in changed:
                assignment[root] = extra.reg(layout.components[root].width)
                changed.add(root)
    recolored = layout.lower(assignment)
    verify_versions(code, recolored, original_size, extra.next)
    controls = {}
    for tick, bundle in enumerate(recolored):
        for i, sl in enumerate(bundle.get("flow", [])):
            if sl[0] == "vselect" and sl[1] in gates:
                controls[sl[1]] = (tick, i, sl)
    removals = []
    for tick, bundle in enumerate(recolored):
        for i, sl in enumerate(bundle.get("valu", [])):
            if sl[0] != "+" or sl[3] not in controls:
                continue
            birth, j, gate = controls[sl[3]]
            high, coeff = gate[2:4]
            if any(
                start + width > high and high + 8 > start or start + width > coeff and coeff + 8 > start
                for t in range(birth, tick)
                for e, ops in recolored[t].items()
                for op in ops
                for start, width in slot_effects(e, op)[0]
            ):
                continue
            bundle["valu"][i] = ["multiply_add", sl[1], high, coeff, sl[2]]
            removals.append((birth, j))
    for t, i in sorted(removals, reverse=True):
        recolored[t]["flow"].pop(i)
    return recolored
