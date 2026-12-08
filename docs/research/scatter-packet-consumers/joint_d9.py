"""Replace two R9 arithmetic corrections with a selected coordinate bias."""

from collections import defaultdict
from scripts.inspect_schedule import slot_effects
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from route_replay import check
from frame import prove
from scripts.research.scratch_reuse_distance import trace


def check_source(code, sites, layout, size, *, logical_source=False):
    issues, _, _, _, operands = trace(code, scratch_size=size)
    sources = iter(operands)
    ports = []
    identifiers = {}
    for issue_id, issue in enumerate(issues):
        identifiers[issue.tick, issue.engine, issue.slot_number] = issue_id
        ports.append([next(sources) for _ in slot_effects(issue.engine, issue.slot)[1]])
    checks = defaultdict(list)
    mids = set()
    expected_reads = {}
    for hs, mid, lo in sites:
        high, add, sub = (identifiers[site] for site in (hs, mid, lo))
        check([issues[x].slot[0] for x in (high, add, sub)] == ["vselect", "+", "-"], "R9 source opcodes")
        check(ports[add][1] == tuple((high, lane) for lane in range(8)), "wrong reaching high-bias select")
        check(ports[sub][0] == tuple((add, lane) for lane in range(8)), "wrong reaching intermediate")
        mids.add(add)
        expected_reads[sub] = add
        checks[hs[0]].append((hs[1], hs[2], ((2, {0, 1}), (3, {(-1538) & 0xFFFFFFFF}), (4, {(-1536) & 0xFFFFFFFF}))))
        checks[lo[0]].append((lo[1], lo[2], ((3, {0, 1}),)))
    for issue_id, args in enumerate(ports):
        for arg, refs in enumerate(args):
            for writer, lane in refs:
                if writer in mids:
                    check(
                        arg == 0 and expected_reads.get(issue_id) == writer, "removed intermediate has another reader"
                    )
    if logical_source:
        physical = code
    else:
        physical = layout.lower(allocate(layout, 1536, repack_one=True))
        verify_versions(code, physical, size, 1536)

    def inspect(t, b, scratch):
        for engine, index, roles in checks.get(t, ()):
            slot = b[engine][index]
            for field, allowed in roles:
                for word in scratch[slot[field] : slot[field] + 8]:
                    check(bool(word.values) and word.values <= allowed, "unproved R9 Boolean or palette operand")

    for header in (7, 8):
        prove(physical, header, before_bundle=inspect, scratch_words=size if logical_source else 1536)


def rewrite(code, extra, groups, *, logical_source=False):
    binds = {}
    for t, b in enumerate(code):
        for e, slots in b.items():
            for i, sl in enumerate(slots):
                binds[id(sl)] = (t, e, i)
    sites = [[binds[id(v)] for v in group] for group in groups]
    old_size = extra.next
    layout = ScratchLayout(code, old_size)
    check_source(code, sites, layout, old_size, logical_source=logical_source)
    assign = {root: c.origin for root, c in layout.components.items()}
    mids = {id(mid) for _, mid, _ in groups}
    roots = set()
    for _, _, sl, ops in layout.slots:
        if id(sl) in mids:
            for field, version, _ in ops:
                if field in (2, 3):
                    roots.add(layout.root(version))
    for root in sorted(roots):
        assign[root] = extra.reg(layout.components[root].width)
    out = layout.lower(assign)
    verify_versions(code, out, old_size, extra.next)
    scalar = [extra.reg(1), extra.reg(1)]
    coeff = [extra.reg(), extra.reg()]
    setup = [
        {"load": [["const", s, v & 0xFFFFFFFF] for s, v in zip(scalar, (-1539, -1537), strict=True)]},
        {"valu": [["vbroadcast", v, s] for v, s in zip(coeff, scalar, strict=True)]},
    ]
    before = defaultdict(list)
    remove = []
    for hs, mid, lo in sites:
        a, e, i = hs
        sel = out[a][e][i]
        b, e, i = mid
        old = out[b][e][i]
        c, e, i = lo
        sub = out[c][e][i]
        check(sel[0] == "vselect" and old[0] == "+" and sub[0] == "-" and a < b < c, "R9 coordinate signature")
        pointer, first_bias = old[2:]
        check(sel[1] == first_bias and sub[2] == old[1], "R9 operands")
        # The pointer and earlier bias must retain their reaching versions
        # from the old intermediate's input through the late correction.
        for t in range(b, c):
            for engine, ss in out[t].items():
                for sl in ss:
                    for base, n in slot_effects(engine, sl)[0]:
                        if sl is old:
                            continue
                        check(
                            all(base + n <= x or x + 8 <= base for x in (pointer, first_bias)), "R9 source overwritten"
                        )
        other = extra.reg()
        joined = extra.reg()
        before[a].append({"flow": [["vselect", other, sel[2], *coeff]]})
        before[c].append({"flow": [["vselect", joined, sub[3], other, first_bias]]})
        out[c][e][i] = ["+", sub[1], pointer, joined]
        remove.append(mid)
    for t, e, i in sorted(remove, reverse=True):
        out[t][e].pop(i)
    for t, b in enumerate(out):
        setup += before[t]
        if any(b.values()):
            setup.append(b)
    return setup


def study():
    import argparse
    import json
    from pathlib import Path

    from aligned import summarize
    from compact import schedule
    from full import build
    from rebind_flow import rebind
    from scripts.research import native_d5_one_anchor

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    for n in (10, 32):
        code, cert = build(
            args.archive, aligned=True, stream_anchor=True, slim=native_d5_one_anchor, d9_groups=range(n)
        )
        rebound, detail = rebind(code, 860, 1720)
        for name, body, receipt in [("joint", code, cert), ("rebound", rebound, detail)]:
            for stage, tape in [("raw", body), ("strict", schedule(body))]:
                print(json.dumps(summarize(f"{n}-{name}", stage, tape, receipt)), flush=True)


if __name__ == "__main__":
    study()
