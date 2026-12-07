"""Delay deterministic pure instructions while retaining every memory operation at its source date."""

from collections import Counter, defaultdict
from itertools import accumulate
import problem
from scripts.inspect_schedule import slot_effects


def check_versions(source, moved):
    def trace(code):
        reaching = {}
        result = {}
        for t, b in enumerate(code):
            pending = {}
            for e, slots in b.items():
                if len(slots) > problem.SLOT_LIMITS[e]:
                    raise ValueError("resource capacity")
                for sl in slots:
                    op = id(sl)
                    if op in result:
                        raise ValueError("repeated source identity")
                    w, r = slot_effects(e, sl)
                    result[op] = tuple(reaching.get(a + i, ("initial", a + i)) for a, width in r for i in range(width))
                    for a, width in w:
                        for i in range(width):
                            if a + i in pending:
                                raise ValueError("simultaneous scratch writers")
                            pending[a + i] = (op, i)
                    if e == "store" or (e == "load" and sl[0] != "const"):
                        result[op] += (("memory tick", t),)
            reaching.update(pending)
        return result

    if trace(source) != trace(moved):
        raise ValueError("changed original operand or memory tick")


def graph(code):
    ops = []
    for t, b in enumerate(code):
        for e, slots in b.items():
            for i, sl in enumerate(slots):
                w, r = slot_effects(e, sl)
                ops.append(
                    (t, e, i, sl, {a + j for a, l in w for j in range(l)}, {a + j for a, l in r for j in range(l)})
                )
    succ = [{} for _ in ops]
    active = {}
    readers = defaultdict(set)
    bytime = defaultdict(list)
    for i, (t, *_) in enumerate(ops):
        bytime[t].append(i)
    for group in bytime.values():
        for i in group:
            w, r = ops[i][-2:]
            for a in r | w:
                if a in active:
                    succ[active[a]][i] = 1
            for a in w:
                for j in readers[a]:
                    succ[j][i] = max(0, succ[j].get(i, 0))
        for i in group:
            for a in ops[i][-1]:
                readers[a].add(i)
        for i in group:
            for a in ops[i][-2]:
                for j in readers[a]:
                    if j != i:
                        succ[j][i] = max(0, succ[j].get(i, 0))
                active[a] = i
                readers[a].clear()
    return ops, succ


def pressure(layout, n, size):
    d = [0] * (2 * size + 2)
    for i, (a, b) in enumerate(zip(layout.born, layout.last_read, strict=True)):
        if i >= n or i in layout.initial_reads:
            d[a] += 1
            d[b + 1] -= 1
    return list(accumulate(d))


def delay(code):
    ops, succ = graph(code)
    dates = [o[0] for o in ops]
    loads = [Counter({e: len(s) for e, s in b.items()}) for b in code]
    for i in reversed(range(len(ops))):
        t, e, _, sl, w, r = ops[i]
        pure = (
            e in ("alu", "valu")
            or (e == "load" and sl[0] == "const")
            or (e == "flow" and sl[0] in ("vselect", "select", "add_imm"))
        )
        if not pure:
            continue
        latest = min((dates[j] - lag for j, lag in succ[i].items()), default=t)
        for new in range(latest, t, -1):
            if loads[new][e] < problem.SLOT_LIMITS[e]:
                dates[i] = new
                loads[t][e] -= 1
                loads[new][e] += 1
                break
    if any(dates[j] < dates[i] + lag for i, row in enumerate(succ) for j, lag in row.items()):
        raise ValueError("scratch ordering")
    out = [{} for _ in code]
    for (t, e, i, sl, w, r), nt in zip(ops, dates, strict=True):
        out[nt].setdefault(e, []).append(sl)
    check_versions(code, out)
    return out, Counter(e for (t, e, *_), nt in zip(ops, dates, strict=True) if nt != t)
