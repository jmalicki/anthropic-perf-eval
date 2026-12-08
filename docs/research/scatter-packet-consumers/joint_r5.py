"""Lift the four already-issued R5 biases into the folded native address chains."""

from collections import defaultdict
from scripts.inspect_schedule import slot_effects
from scripts.research.scratch_reuse_distance import trace
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from route_replay import check
from frame import prove


def source_sites(ssa, staged, weight, groups):
    data = {o["id"]: o for o in ssa["ops"]}

    def find(op):
        raw = data[op["id"]]
        slot = [raw["slot"][0], *map(int, raw["slot"][1:])]
        if op["opcode"] == "multiply_add" and slot[3] == 137:
            slot[3] = weight
        issued = staged[raw["cycle"]][raw["engine"]]
        check(issued.count(slot) == 1, "R5 physical site")
        return issued[issued.index(slot)]

    result = {}
    for g in (0, *groups):
        result[g] = [
            find(o)
            for o in ssa["ssa_ops"]
            if o["source_info"]["round"] == 5
            and o["source_info"]["phase"] == "tree_access"
            and o["source_info"]["group"] == g
            and o["opcode"] in ("vselect", "multiply_add")
        ]
    a, b, *_ = result[0]
    return (a, b), [result[g] for g in groups]


def rewrite(code, extra, reference, groups, retained):
    old_size = extra.next
    layout = ScratchLayout(code, old_size)
    issues, _, _, _, operands = trace(code, scratch_size=old_size)
    sources = iter(operands)
    ports = [[next(sources) for _ in slot_effects(ii.engine, ii.slot)[1]] for ii in issues]
    ids = {id(ii.slot): k for k, ii in enumerate(issues)}
    refa, refb = (ids[id(v)] for v in reference)
    chains = [[ids[id(v)] for v in group] for group in groups]
    check(len({i for chain in chains for i in chain}) == 3 * len(chains), "overlapping R5 offers")
    mids = set()
    targets = {}
    checks = defaultdict(list)
    for c in (refa, refb):
        ii = issues[c]
        check(ii.slot[0] == "vselect", "palette supplier")
        checks[ii.tick].append((ii, "palette"))
    for hs, mid, lo in chains:
        a, b, c = [issues[i] for i in (hs, mid, lo)]
        check(
            [v.slot[0] for v in (a, b, c)] == ["vselect", "multiply_add", "multiply_add"] and a.tick < b.tick < c.tick,
            "R5 signature",
        )
        check(
            ports[mid][2] == tuple((hs, i) for i in range(8)) and ports[lo][2] == tuple((mid, i) for i in range(8)),
            "wrong R5 intermediate reaching version",
        )
        check(max(issues[refa].tick, issues[refb].tick) < a.tick, "complementary palettes used before their witnesses")
        check(ports[hs][1:] == [ports[refb][2], ports[refa][2]], "different original bias versions")
        mids.add(mid)
        targets[lo] = mid
        checks[a.tick].append((a, "high"))
        checks[c.tick].append((c, "low"))
    for i, args in enumerate(ports):
        for n, refs in enumerate(args):
            for w, _ in refs:
                if w in mids:
                    check(n == 2 and targets.get(i) == w, "other R5 intermediate reader")
    original = layout.lower(allocate(layout, 1536, repack_one=True))
    verify_versions(code, original, old_size, 1536)

    def inspect(t, b, s):
        for ii, kind in checks.get(t, ()):
            sl = b[ii.engine][ii.slot_number]
            for i in range(8):
                if kind == "palette":
                    x, y = s[sl[3] + i].const, s[sl[4] + i].const
                    check(x is not None and y is not None and x == (y - 4) & 0xFFFFFFFF, "unproved complementary bias")
                else:
                    value = s[sl[2] + i].values
                    check(bool(value) and value <= {0, 1}, "unproved R5 bit")
                    if kind == "low":
                        check(s[sl[3] + i].const == 0xFFFFFFFC, "wrong R5 digit weight")

    for header in (7, 8):
        prove(original, header, before_bundle=inspect)
    roots = set()
    for _, _, sl, ops in layout.slots:
        i = ids[id(sl)]
        for field, version, _ in ops:
            if (i in mids and field >= 2) or (i in (refa, refb) and field == 3):
                roots.add(layout.root(version))
    bases = {r: c.origin for r, c in layout.components.items()}
    for r in sorted(roots):
        bases[r] = extra.reg(layout.components[r].width)
    out = layout.lower(bases)
    verify_versions(code, out, old_size, extra.next)

    def at(i):
        site = issues[i]
        return out[site.tick][site.engine][site.slot_number]

    keep = [[at(ids[id(o)]) for o in g] for g in retained]
    comps = [at(i)[3] for i in (refb, refa)]
    before = defaultdict(list)
    removals = []

    def unchanged(base, start, stop, omitted=None):
        for t in range(start, stop):
            for e, slots in out[t].items():
                for slot in slots:
                    if slot is omitted:
                        continue
                    check(
                        all(x + n <= base or base + 8 <= x for x, n in slot_effects(e, slot)[0]),
                        "needed R5 value overwritten",
                    )

    for hs, mid, lo in chains:
        a, b, c = [issues[i] for i in (hs, mid, lo)]
        high, mul, tail = map(at, (hs, mid, lo))
        for i, base in zip((refb, refa), comps, strict=True):
            unchanged(base, issues[i].tick, a.tick)
        for base in mul[2:]:
            unchanged(base, b.tick, c.tick, mul)
        other, joined = extra.reg(), extra.reg()
        before[a.tick].append({"flow": [["vselect", other, high[2], *comps]]})
        before[c.tick].append({"flow": [["vselect", joined, tail[2], other, mul[4]]]})
        out[c.tick][c.engine][c.slot_number] = ["multiply_add", tail[1], mul[2], mul[3], joined]
        removals.append((b.tick, b.engine, b.slot_number))
    for t, e, i in sorted(removals, reverse=True):
        out[t][e].pop(i)
    result = []
    for t, b in enumerate(out):
        result.extend(before[t])
        if any(b.values()):
            result.append(b)
    return result, keep


def study():
    import argparse
    from pathlib import Path
    import json
    from full import build
    from aligned import summarize
    from compact import schedule
    from rebind_flow import rebind
    from scripts.research import native_d5_one_anchor

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    args = p.parse_args()
    for n, m in ((10, 0), (24, 0), (5, 5), (24, 32)):
        code, cert = build(
            args.archive,
            aligned=True,
            stream_anchor=True,
            slim=native_d5_one_anchor,
            r5_groups=iter(range(8, 8 + n)),
            d9_groups=range(m),
        )
        arm = f"r5-{n}-r9-{m}"
        if n + m == 10:
            code, report = rebind(code, 860, 1720)
            cert = {"scratch": cert, "rebind": report}
        for name, tape in (("raw", code), ("strict", schedule(code))):
            print(json.dumps(summarize(arm, name, tape, cert)), flush=True)


if __name__ == "__main__":
    study()
