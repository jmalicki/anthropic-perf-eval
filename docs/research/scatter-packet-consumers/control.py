"""Complete physical control on the seven-field producer with ordinary width-three D7."""

import json
from replay import run
from argparse import ArgumentParser
from collections import defaultdict
from pathlib import Path
from hashlib import sha256

from consume import consume
from route_replay import (
    Extra,
    Index,
    check,
    certified_packet_families,
    instrument_records,
    load_study,
    local,
    upstream,
)


def groups_for(idx, ssa, groups):
    def addr(r):
        return ssa["vreg_to_addr"][f"VReg {{ id: {r[0]}, width: {r[1].capitalize()} }}"]

    return [
        (
            idx.op(parent)["source_info"]["group"],
            [idx.ops[j] for j in idx.gathers[parent]],
            (addr(h), idx.op(h)["cycle"]),
            addr(target),
            (addr(l), idx.op(l)["cycle"]),
        )
        for parent, target, (h, l), forms in groups
    ]


def build(archive):
    kernel, report = load_study(archive)
    tape = kernel["instrs"]
    ssa = json.loads((archive / "native.ssa.json").read_bytes())
    idx = Index(ssa)

    def addr(r):
        return ssa["vreg_to_addr"][f"VReg {{ id: {r[0]}, width: {r[1].capitalize()} }}"]

    place = report["placement"]
    first = report["first_lookup"] - 1
    last = report["last_lookup"]
    cases = certified_packet_families(idx, tape, addr, first, last)
    check(len(cases) == 32, "missing families")
    fields = {}
    for r in range(32):
        pos = place["base"] + 7 * r + ((r >> place["changed_bit"]) & 1) * (place["new_weight"] - place["dense_weight"])
        for j in range(3):
            fields[pos + j] = ("load", 24 + 3 * r + j, 0)
        for q in range(4):
            fields[pos + 3 + q] = ("pointer", 120 + 3 * (4 * r + 3 - q), 0)
    backing = {i: report["placement_backing"][i] for i in fields}
    probe, _ = instrument_records(
        tape, backing, fields, tree_words=2047, slab_words=512, after=first, restore_after=last
    )
    extra = Extra()
    before = defaultdict(list)
    after = defaultdict(list)
    setup = []
    tree = extra.reg(1)
    slab = extra.reg(1)
    va = extra.reg()
    vb = extra.reg()
    setup += [
        {"load": [["const", tree, 4], ["const", slab, 5]]},
        {"load": [["load", tree, tree], ["load", slab, slab]]},
        {"flow": [["add_imm", tree, tree, place["base"]]]},
        {"flow": [["add_imm", slab, slab, 24]]},
        {"valu": [["vbroadcast", va, tree], ["vbroadcast", vb, slab]]},
    ]
    coeff = {}
    for c in (pow(3, -1, 1 << 32), 7, place["new_weight"] - place["dense_weight"], place["changed_bit"]):
        scalar = extra.reg(1)
        coeff[c] = extra.reg()
        setup += [{"load": [["const", scalar, c]]}, {"valu": [["vbroadcast", coeff[c], scalar]]}]
    pointers = {}
    for parent, target, bits, fs in cases:
        g = idx.op(parent)["source_info"]["group"]
        ptr = extra.reg()
        hi = extra.reg()
        o = idx.op(parent)
        after[o["cycle"]] += [
            {"valu": [["-", ptr, addr(parent), vb]]},
            {"valu": [["*", ptr, ptr, coeff[pow(3, -1, 1 << 32)]]]},
            {"valu": [[">>", hi, ptr, coeff[place["changed_bit"]]], ["multiply_add", ptr, ptr, coeff[7], va]]},
            {"valu": [["multiply_add", ptr, hi, coeff[place["new_weight"] - place["dense_weight"]], ptr]]},
        ]
        pointers[g] = ptr
    return consume(
        tape,
        tape,
        ssa,
        367,
        extra,
        setup,
        before,
        after,
        groups_for(idx, ssa, cases),
        pointers,
        first,
        last,
        probe.overwrite,
        probe.restore,
    )


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    args = p.parse_args()
    code, peak = build(args.archive)
    print(
        json.dumps(
            {
                "bundles": len(code),
                "peak": peak,
                "digest": sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest(),
                "issues": {e: sum(len(b.get(e, ())) for b in code) for e in local.SLOT_LIMITS},
            }
        ),
        flush=True,
    )
    for m in (local, upstream):
        for seed in (1, 67, 123, 9241):
            print(json.dumps(run(m, code, seed)), flush=True)
