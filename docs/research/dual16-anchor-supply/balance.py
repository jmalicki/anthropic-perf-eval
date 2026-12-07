"""Rebind FLOW immediates on the same date using proved constant ALU operands."""

from copy import deepcopy
import sys
from suppliers import HERE

sys.path.insert(0, str(HERE.parent / "aligned-seven-pointer"))
from producer import analyze_setup
from scripts.inspect_schedule import slot_effects


def shift(code, target=860):
    old = sum(len(b.get("flow", ())) for b in code)
    remaining = max(0, old - target)
    result = deepcopy(code)
    left, _ = analyze_setup(code, 7, ticks=len(code), wordwise=True)
    right, _ = analyze_setup(code, 8, ticks=len(code), wordwise=True)
    vals = [(0, 0)] * 1536
    cert = []
    extra = {}
    mask = (1 << 32) - 1
    for t, b in enumerate(code):
        for i, slot in enumerate(b.get("flow", ())):
            if not remaining or slot[0] != "add_imm":
                continue
            _, dest, src, c = slot
            known = {value: word for word, value in enumerate(vals) if None not in value}
            replacement = None
            for sign, op in ((1, "+"), (-1, "-")):
                val = (sign * c) & mask
                if (val, val) in known:
                    replacement = [op, dest, src, known[val, val]]
                    break
            if replacement is None and None not in vals[src]:
                a, bv = vals[src]
                tgt = (a + c) & mask, (bv + c) & mask
                for (x, y), word in known.items():
                    delta = (tgt[0] - x) & mask, (tgt[1] - y) & mask
                    if delta in known:
                        replacement = ["+", dest, word, known[delta]]
                        break
                    delta = (x - tgt[0]) & mask, (y - tgt[1]) & mask
                    if delta in known:
                        replacement = ["-", dest, word, known[delta]]
                        break
            if replacement and len(b.get("alu", ())) >= 12:
                written = {
                    w
                    for e, ops in b.items()
                    for j, o in enumerate(ops)
                    if (e, j) != ("flow", i)
                    for a, n in slot_effects(e, o)[0]
                    for w in range(a, a + n)
                }
                if any(x in written for x in replacement[2:]):
                    continue
                extra[t] = replacement
            if replacement:
                result[t]["flow"].remove(slot)
                if t not in extra:
                    result[t].setdefault("alu", []).append(replacement)
                remaining -= 1
                cert.append(dict(tick=t, old=slot, new=replacement))
        for eng, ops in b.items():
            for k, op in enumerate(ops):
                w, _ = slot_effects(eng, op)
                for base, n in w:
                    for lane in range(n):
                        key = ((t, eng, k), lane)
                        vals[base + lane] = left.get(key), right.get(key)
    return [
        b for t, bundle in enumerate(result) for b in ([bundle, {"alu": [extra[t]]}] if t in extra else [bundle])
    ], cert
