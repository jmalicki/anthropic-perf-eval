"""Run full seven-field/two-bank lowering against both physical Machines."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
from hashlib import sha256
from control import consume, Extra, groups_for, Index, run, local, upstream
from discover import families
from scripts.research import native_d5_seven_fields as producer
from audit import readout_patch
from scratch_repack import verify
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions


def r9(tape, ssa, staged, pointer_delta=0):
    definitions = {o["dest"]: o for o in ssa["ssa_ops"]}
    physical = {o["id"]: o for o in ssa["ops"]}

    def src(o, k):
        v = o["srcs"][k]["VReg"]
        return definitions[f"v{v['id']}_{v['width'][0]}"]

    def sl(o):
        op = physical[o["id"]]["slot"]
        return [op[0], *map(int, op[1:])]

    groups = []
    edits = {}
    deletes = {}
    for g in range(32):
        hs, mid, lo = [
            o
            for o in ssa["ssa_ops"]
            if o["source_info"]["group"] == g
            and o["source_info"]["round"] == 9
            and o["source_info"]["phase"] == "tree_access"
            and o["opcode"] in ("vselect", "multiply_add")
        ]
        a, b = src(mid, 1), src(lo, 1)
        for op, c in ((a, -1537), (b, -1535)):
            const = src(op, 0)
            edits[const["id"]] = const, ["const", sl(const)[1], (c - pointer_delta) & 0xFFFFFFFF]
        groups.append((hs["id"], mid["id"], lo["id"]))
        for k in (1, 2):
            bc = src(hs, k)
            sub = src(bc, 0)
            for old in [bc, sub, src(sub, 0), src(sub, 1)]:
                deletes[old["id"]] = old
        so, mo, fo = sl(hs), sl(mid), sl(lo)
        edits[hs["id"]] = hs, [*so[:3], sl(a)[1], sl(b)[1]]
        edits[mid["id"]] = mid, ["+", mo[1], mo[2], mo[4]]
        edits[lo["id"]] = lo, ["-", fo[1], fo[4], fo[2]]
    for o, new in edits.values():
        slots = staged[o["cycle"]][o["engine"]]
        slots[slots.index(sl(o))] = new
    for o in deletes.values():
        staged[o["cycle"]][o["engine"]].remove(sl(o))
    return [[edits[i][1] for i in group] for group in groups]


def build(
    archive,
    layout=None,
    *,
    aligned=False,
    uniform_sink=False,
    pointer_fields=4,
    stream_anchor=False,
    slim=None,
    embed=False,
    extend=False,
    d9_groups=(),
    r5_groups=(),
    interleaved=False,
    two_anchor_groups=(),
    dual_reload=False,
    logical_only=False,
):
    r5_groups = tuple(r5_groups)
    two_anchor_groups = tuple(two_anchor_groups)
    if interleaved and (r5_groups or extend):
        raise ValueError("interleaved layout cannot combine with joint R5 or lifetime extension")
    if two_anchor_groups and (
        not interleaved
        or not stream_anchor
        or not aligned
        or slim is None
        or slim.LAYOUT.fields != 5
        or embed
        or extend
    ):
        raise ValueError("two-anchor groups require the five-field interleaved streaming layout")
    if dual_reload and not two_anchor_groups:
        raise ValueError("dual reload requires selected groups")
    tape, ssa, staged, prefix, report = (
        slim.build(archive) if slim else producer.build(archive, aligned=True) if aligned else producer.build(archive)
    )
    for t, e, i, old, new in readout_patch(tape, ssa):
        # D7 late banks occupy a fresh virtual interval, later globally recolored.
        redirected = [new[0], *(v - 1400 + 1900 if 1400 <= v < 1484 else v for v in new[1:])]
        slots = staged[t][e]
        slots[slots.index(old)] = redirected
    if d9_groups and (slim is None or not aligned or (not stream_anchor and not logical_only) or extend):
        raise ValueError("joint D9 requires the aligned slim streamed source")
    if r5_groups:
        if slim is None or not aligned or not stream_anchor or extend:
            raise ValueError("joint R5 requires the aligned slim streamed source")
        from joint_r5 import source_sites

        r5_reference, r5_sites = source_sites(ssa, staged, slim.NEGATIVE_FOUR, r5_groups)
    if interleaved:
        from interleaved import mark, check_layout, DEFAULT_PARAMS

        params = getattr(slim, "PARAMS", DEFAULT_PARAMS)
        check_layout(slim.LAYOUT, params)
        interleaved_sites = mark(ssa, staged)
    d9_sites = r9(tape, ssa, staged, int(aligned))
    idx = Index(ssa)
    cases = [
        f
        for f in families(idx)
        if idx.op(f[0])["source_info"]["round"] == 5 and tuple(x.offset for x in f[3]) == (33, 30, 27, 24)
    ]
    groups = groups_for(idx, ssa, cases)
    ptrs = {}
    for g, parents, high, target, low in groups:
        raw = next(o for o in ssa["ops"] if o["id"] == parents[0]["id"])
        ptrs[g] = raw["reads"][0]
    extra = Extra()
    before = defaultdict(list)
    after = defaultdict(list)
    if aligned:
        after.update({t: list(bs) for t, bs in prefix.items()})
    else:
        after[0] = list(prefix)

    def pack(code, extra):
        d9_selected = [d9_sites[i] for i in d9_groups]
        if interleaved:
            from interleaved import rewrite as stage_tables

            code, removed, d9_selected = stage_tables(code, extra, interleaved_sites, d9_selected, params)
        if r5_groups:
            from joint_r5 import rewrite as lift_r5

            code, d9_selected = lift_r5(code, extra, r5_reference, r5_sites, d9_selected)
        if d9_groups:
            from joint_d9 import rewrite

            code = rewrite(code, extra, d9_selected, logical_source=logical_only)
        if two_anchor_groups:
            from stream import forward_captures

            code, survivors = forward_captures(code, extra)
        if logical_only:
            return extra.next, code
        layout = ScratchLayout(code, extra.next)
        physical = layout.lower(allocate(layout, 1536, repack_one=True))
        verify_versions(code, physical, extra.next, 1536)
        cert = verify(code, physical, source_words=extra.next, budget=1536)
        if interleaved:
            cert["interleaved"] = removed
        if two_anchor_groups:
            cert["captured_lanes"] = survivors
        return physical, cert

    if stream_anchor:
        if not aligned:
            raise ValueError("streamed anchor requires aligned fields")
        from stream import stream

        return stream(
            staged,
            ssa,
            extra,
            groups,
            prefix,
            layout or pack,
            negative_four=slim.NEGATIVE_FOUR if slim else None,
            embed=embed,
            bank_pointers=report.get("bank_pointers") if embed else None,
            bank_offsets=tuple(sorted(report["bank_pointers"])) if interleaved else (159, 167),
            extend=extend,
            two_anchor_groups=set(two_anchor_groups),
            dual_reload=dual_reload,
        )
    return consume(
        staged,
        tape,
        ssa,
        min(report.get("bank_pointers", {159: None})),
        extra,
        [],
        before,
        after,
        groups,
        ptrs,
        -1,
        -1,
        [],
        [],
        bank_saved=True,
        uniform_sink=uniform_sink,
        pointer_fields=pointer_fields,
        late_setup=aligned,
        relayout=layout or pack,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    args = p.parse_args()
    code, cert = build(args.archive)
    print(
        json.dumps(
            {
                "digest": sha256(json.dumps(code, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                "bundles": len(code),
                "resources": {e: sum(len(b.get(e, ())) for b in code) for e in local.SLOT_LIMITS},
                "repack": cert,
            }
        ),
        flush=True,
    )
    for model in (local, upstream):
        for seed in (1, 67, 123, 9241):
            print(json.dumps(run(model, code, seed)), flush=True)
