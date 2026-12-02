#!/usr/bin/env python3
"""Count redundant pure ops and cancelling XOR pairs in a scheduler output JSON.

docs/TRANSFORM_RULE_CATALOGUE.md, "Candidates found while reading", lists three rewrites
that were inferred from the emitter. This script counts their sites in the SSA program a
build actually scheduled (`ssa_ops` of a `--output-json` file, i.e. after DCE), so the
counts are of ops that reach the kernel:

1. Redundant pure ops. Global value numbering over the SSA program: two ops with the same
   opcode whose operands have the same value numbers compute the same value (proof
   `R26-cse-pure-op`; operands of the commutative opcodes are compared as a set). Every op
   after the first of a class is redundant. This covers the per-group true-value Add at
   Standard depths 1/2 and the mirrored gather base of a level visited twice. Loads and
   stores are never merged (that needs memory facts).
2. XOR pairs that cancel (proof `R27-xor-pair-cancel`): `(x ^ k) ^ (y ^ k) = x ^ y`, and
   with a broadcast of a scalar XOR, `(x ^ B(c)) ^ B(t ^ c) = x ^ B(t)`. This is the
   round-0 entry XOR against the root pre-XORed with the deferred hash constant. An inner
   vector XOR disappears when the outer XOR is its only reader; a broadcast disappears
   only when every reader is such a site, otherwise the rewrite needs a new broadcast.

For each redundant op the script also says whether lowering emitted a kernel op for it.
The capacity floor of `scripts.schedule_report` is recomputed for the program `--rewrite`
produces: the ops counted as removed are the ones missing from it, so an op that stays live
for another reason (a lane alias, a reader CSE hands it) is not counted.

Usage:
    uv run python -m scripts.cse_candidates sched.json [more.json ...] [--markdown] [--ids] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict

from scripts.inspect_schedule import Schedule
from scripts.schedule_report import NON_SHIFTABLE_OPCODES, analyze, emission_floor

COMMUTATIVE = {"+", "*", "^", "&", "|", "=="}
# Engines whose ops are pure functions of their operands. const_choice sits on the load
# engine but materialises an immediate, so it is pure as well.
PURE_ENGINES = {"alu", "valu", "flow"}
VLEN = 8


def vector_equivalents(op: dict) -> float:
    """Capacity cost of one SSA op in vector-op equivalents (the unit of the capacity floor)."""
    if op["engine"] == "valu":
        return 1.0
    if op["engine"] == "alu":
        return 1.0 / VLEN
    return 0.0


def _is_pure(op: dict) -> bool:
    if op.get("dest") is None:
        return False
    if op["opcode"] == "const_choice":
        return True
    return op["engine"] in PURE_ENGINES


def _dest_id(op: dict) -> int:
    return int(op["dest"][1:].split("_")[0])


def value_numbers(ssa_ops: list[dict]) -> tuple[dict[int, int], dict[int, int]]:
    """Value number per SSA op id, and per VReg id.

    An op that is not pure (a load), and a VReg no op defines (a decomposed lane), gets a
    number of its own.
    """
    vn_of_vreg: dict[int, int] = {}
    vn_of_op: dict[int, int] = {}
    table: dict[tuple, int] = {}
    counter = iter(range(1, 1 << 62))

    def operand_key(src: dict):
        if "Imm" in src:
            return ("imm", src["Imm"])
        vid = src["VReg"]["id"]
        if vid not in vn_of_vreg:
            vn_of_vreg[vid] = next(counter)
        return ("vn", vn_of_vreg[vid])

    for op in ssa_ops:
        srcs = [operand_key(s) for s in op["srcs"]]
        if _is_pure(op):
            if op["opcode"] in COMMUTATIVE:
                srcs = sorted(srcs)
            key = (op["opcode"], op["dest"].endswith("_v"), tuple(srcs))
            if key not in table:
                table[key] = next(counter)
            vn = table[key]
        else:
            vn = next(counter)
        vn_of_op[op["id"]] = vn
        if op.get("dest") is not None:
            vn_of_vreg[_dest_id(op)] = vn
    return vn_of_op, vn_of_vreg


def site_label(op: dict) -> str:
    """Where an op comes from: opcode, engine, region kind (or phase), tree depth."""
    region = op.get("region") or {}
    info = op.get("source_info") or {}
    kind = region.get("kind") or info.get("phase") or "?"
    depth = info.get("tree_depth")
    depth_text = f" d{depth}" if depth is not None else ""
    return f"{op['opcode']} [{op['engine']}] {kind}{depth_text}"


def redundant_ops(sched: dict) -> list[dict]:
    """Every pure op whose value an earlier op already computes: `{"op", "first"}`.

    An op whose result is a vector with lane aliases, or one of the lanes
    (`vector_group_lanes`), is never reported: the alias table names its VReg, so readers
    cannot simply be pointed at another op. It can still be the first op of a class.
    """
    ssa_ops = sched["ssa_ops"]
    vn_of_op, _ = value_numbers(ssa_ops)
    aliased: set[int] = set()
    for key, lanes in (sched.get("vector_group_lanes") or {}).items():
        aliased.add(int(key))
        aliased.update(lanes)
    first: dict[int, int] = {}
    out = []
    for op in ssa_ops:
        if not _is_pure(op):
            continue
        vn = vn_of_op[op["id"]]
        if vn in first and _dest_id(op) in aliased:
            continue
        if vn in first:
            out.append({"op": op, "first": first[vn]})
        else:
            first[vn] = op["id"]
    return out


def cancelling_xors(sched: dict) -> list[dict]:
    """Outer vector XORs whose two operands contain the same XOR term.

    An operand is expanded one level into XOR terms: a vector XOR into its two operands, a
    vbroadcast of a scalar XOR into the broadcasts of that XOR's operands (R27, second
    obligation), anything else into itself. A term is `("B", value number of a scalar)` for a
    broadcast and `("V", value number)` otherwise, so `x ^ B(c)` and `B(t ^ c)` share
    `("B", c)`: `(x ^ B(c)) ^ B(t ^ c) = x ^ B(t)`.

    Returns per site the outer op, the inner vector XORs that no other op reads, the
    broadcast operands with their readers, the scalar XOR behind each such broadcast with
    its readers, and the scalars that need a broadcast the program does not have. These
    describe the site. What the rewrite actually removes is decided by `rewrite`, which
    applies it and removes what is then unread (lane aliases included); `analyse` counts
    from that.
    """
    ssa_ops = sched["ssa_ops"]
    _, vn_of_vreg = value_numbers(ssa_ops)
    by_dest: dict[int, dict] = {}
    readers: dict[int, list[int]] = defaultdict(list)
    broadcast_of: set[int] = set()  # value numbers of scalars that some vbroadcast reads
    for op in ssa_ops:
        if op.get("dest") is not None:
            by_dest[_dest_id(op)] = op
        for src in op["srcs"]:
            if "VReg" in src:
                readers[src["VReg"]["id"]].append(op["id"])
        if op["opcode"] == "vbroadcast":
            broadcast_of.add(vn_of_vreg[op["srcs"][0]["VReg"]["id"]])

    def vreg_srcs(op: dict) -> list[int] | None:
        if len(op["srcs"]) != 2 or not all("VReg" in s for s in op["srcs"]):
            return None
        return [s["VReg"]["id"] for s in op["srcs"]]

    # A VReg that holds each term: the vector itself for "V", the scalar to broadcast for "B".
    holder: dict[tuple, int] = {}

    def leaf(vid: int) -> tuple:
        op = by_dest.get(vid)
        if op is not None and op["opcode"] == "vbroadcast":
            scalar_id = op["srcs"][0]["VReg"]["id"]
            term = ("B", vn_of_vreg[scalar_id])
            holder.setdefault(term, scalar_id)
            return term
        term = ("V", vn_of_vreg[vid])
        holder.setdefault(term, vid)
        return term

    def terms(vid: int) -> tuple[set, dict | None, str]:
        """XOR terms of an operand, the op that would go away, and its kind."""
        op = by_dest.get(vid)
        if op is not None and op["opcode"] == "^" and op["engine"] == "valu" and vreg_srcs(op):
            x, y = vreg_srcs(op)
            return {leaf(x)} ^ {leaf(y)}, op, "xor"
        if op is not None and op["opcode"] == "vbroadcast":
            scalar = by_dest.get(op["srcs"][0]["VReg"]["id"])
            if scalar is not None and scalar["opcode"] == "^" and vreg_srcs(scalar):
                x, y = vreg_srcs(scalar)
                for scalar_id in (x, y):
                    holder.setdefault(("B", vn_of_vreg[scalar_id]), scalar_id)
                return {("B", vn_of_vreg[x])} ^ {("B", vn_of_vreg[y])}, op, "broadcast"
        return {leaf(vid)}, None, "leaf"

    out = []
    for op in ssa_ops:
        if op["opcode"] != "^" or op["engine"] != "valu" or not vreg_srcs(op):
            continue
        a_id, b_id = vreg_srcs(op)
        (ta, op_a, kind_a), (tb, op_b, kind_b) = terms(a_id), terms(b_id)
        if (kind_a == "leaf" and kind_b == "leaf") or not (ta & tb):
            continue
        inner = [(o, k, vid) for o, k, vid in ((op_a, kind_a, a_id), (op_b, kind_b, b_id)) if o is not None]
        # Broadcast vectors this site already reads, by the value number of their scalar: the
        # rewritten XOR keeps reading its own one rather than another group's.
        own_broadcast: dict[int, int] = {}
        for inner_op, kind, vid in ((op_a, kind_a, a_id), (op_b, kind_b, b_id)):
            for leaf_vid in vreg_srcs(inner_op) if kind == "xor" else [vid] if kind == "leaf" else []:
                leaf_op = by_dest.get(leaf_vid)
                if leaf_op is not None and leaf_op["opcode"] == "vbroadcast":
                    own_broadcast.setdefault(vn_of_vreg[leaf_op["srcs"][0]["VReg"]["id"]], leaf_vid)
        out.append(
            {
                "op": op,
                "inner": [o for o, _, _ in inner],
                "removable": [o for o, k, vid in inner if k == "xor" and len(readers[vid]) == 1],
                "broadcasts": [(o, readers[vid]) for o, k, vid in inner if k == "broadcast"],
                # Per broadcast operand: the scalar XOR it broadcasts and that scalar's readers.
                "broadcast_sources": [
                    (o["id"], by_dest[o["srcs"][0]["VReg"]["id"]], readers[o["srcs"][0]["VReg"]["id"]])
                    for o, k, _ in inner
                    if k == "broadcast"
                ],
                "new_broadcasts": sorted(t[1] for t in (ta ^ tb) if t[0] == "B" and t[1] not in broadcast_of),
                # What is left of the outer XOR: (kind, value number, a VReg holding it, and
                # for a broadcast term the vector this site already reads, or -1).
                "residual": sorted(
                    (t[0], t[1], holder[t], own_broadcast.get(t[1], -1) if t[0] == "B" else -1) for t in (ta ^ tb)
                ),
            }
        )
    return out


def rewrite(sched: dict, cse: bool = True, xor: bool = True) -> dict:
    """A copy of the scheduler JSON whose SSA program has the rewrites applied.

    Only `ssa_ops` changes (the schedule, addresses and lowered ops in the copy no longer
    describe it): redundant ops are dropped and their readers read the first op of the class
    (R26); the outer XOR of a cancelling pair reads what is left of its operands, with a new
    vbroadcast where the program has none of that scalar (R27; a site whose operands do not
    leave exactly two terms is left alone); pure ops left without a reader are then removed. The result is input for `verification.ssa_equivalence`, which
    proves it equal to the original program; it is not a schedulable build.
    """
    out = {**sched, "ssa_ops": json.loads(json.dumps(sched["ssa_ops"]))}
    ops = out["ssa_ops"]
    by_id = {op["id"]: op for op in ops}

    def redirect(old_vid: int, new_vid: int, old_op: int, new_op: int) -> None:
        for op in ops:
            for src in op["srcs"]:
                if "VReg" in src and src["VReg"]["id"] == old_vid:
                    src["VReg"]["id"] = new_vid
            if old_op in op.get("dep_ids", []):
                op["dep_ids"] = sorted({new_op if d == old_op else d for d in op["dep_ids"]})

    if xor:
        sites = cancelling_xors(out)
        definer = {_dest_id(op): op["id"] for op in ops if op.get("dest") is not None}
        vn_of_vreg = value_numbers(ops)[1]
        broadcast_dest = {
            vn_of_vreg[op["srcs"][0]["VReg"]["id"]]: _dest_id(op)
            for op in reversed(ops)
            if op["opcode"] == "vbroadcast"
        }
        next_op = max(by_id) + 1
        next_vreg = max(definer) + 1
        for site in sites:
            if len(site["residual"]) != 2:
                continue
            outer = by_id[site["op"]["id"]]
            position = ops.index(outer)
            srcs = []
            for kind, vn, vid, own in site["residual"]:
                if kind == "B" and own >= 0:
                    vid = own
                elif kind == "B" and vn in broadcast_dest:
                    vid = broadcast_dest[vn]
                elif kind == "B":
                    new = {
                        "cycle": 0,
                        "dep_ids": [definer[vid]] if vid in definer else [],
                        "dest": f"v{next_vreg}_v",
                        "engine": "valu",
                        "id": next_op,
                        "opcode": "vbroadcast",
                        "source_info": dict(outer["source_info"]),
                        "srcs": [{"VReg": {"id": vid, "width": "scalar"}}],
                        "var_type": "temporary",
                    }
                    ops.insert(position, new)
                    by_id[next_op] = new
                    definer[next_vreg] = next_op
                    broadcast_dest[vn] = vid = next_vreg
                    next_op += 1
                    next_vreg += 1
                    position += 1
                srcs.append(vid)
            outer["srcs"] = [{"VReg": {"id": vid, "width": "vector"}} for vid in srcs]
            outer["dep_ids"] = sorted({definer[vid] for vid in srcs if vid in definer})

    if cse:
        for item in redundant_ops(out):
            op = item["op"]
            redirect(_dest_id(op), _dest_id(by_id[item["first"]]), op["id"], item["first"])
            ops.remove(op)

    while True:  # dead pure ops (the inner XORs, a broadcast and its scalar XOR)
        read = {src["VReg"]["id"] for op in ops for src in op["srcs"] if "VReg" in src}
        # A vector and its 8 lane VRegs alias: a read of either side reads the other.
        for key, lanes in (out.get("vector_group_lanes") or {}).items():
            if int(key) in read:
                read.update(lanes)
            if read.intersection(lanes):
                read.add(int(key))
        dead = [op for op in ops if _is_pure(op) and _dest_id(op) not in read]
        if not dead:
            break
        for op in dead:
            ops.remove(op)
    return out


def _floor(rep: dict, vector_removed: int = 0, non_shiftable_removed: int = 0, scalar_removed: int = 0) -> dict:
    """The capacity floor of scripts.schedule_report with some ops taken out of the emission."""
    emission = rep["emission"]
    counts = {name: rep["engines"][name]["ops"] for name in ("load", "flow", "store")}
    vector_ops = emission["vector_ops"] - vector_removed
    max_shift = None
    if emission["non_shiftable_vector_ops"] is not None:
        max_shift = max(0, vector_ops - (emission["non_shiftable_vector_ops"] - non_shiftable_removed))
    floor = emission_floor(
        vector_ops,
        emission["native_scalar_ops"] - scalar_removed,
        counts["load"],
        counts["flow"],
        counts["store"],
        max_shift,
    )
    return {
        "cycles": floor["cycles"],
        "binding": floor["binding"],
        "terms": floor["terms"],
        "vector_op_equivalents": floor["vector_op_equivalents"],
    }


def removed_by_rewrite(sched: dict, schedule: Schedule, cse: bool, xor: bool) -> dict:
    """What `rewrite` takes out of the program and what it adds, by diffing the two programs.

    Counting from the rewritten program keeps the floors exact where an estimate per site
    would not be: an op read through a lane alias, a site the rewrite leaves alone, or an
    inner XOR that CSE hands another reader all stay, and are not counted. A removed op
    counts only if lowering emitted a kernel op for it.
    """
    before = {op["id"]: op for op in sched["ssa_ops"]}
    after = {op["id"]: op for op in rewrite(sched, cse=cse, xor=xor)["ssa_ops"]}
    gone = [op for op_id, op in before.items() if op_id not in after and schedule.lowered_of.get(op_id)]
    new = [op for op_id, op in after.items() if op_id not in before]

    def count(ops: list[dict], test) -> int:
        return sum(1 for op in ops if test(op))

    def vector(op: dict) -> bool:
        return op["engine"] == "valu"

    def fixed(op: dict) -> bool:
        return op["engine"] == "valu" and op["opcode"] in NON_SHIFTABLE_OPCODES

    def scalar(op: dict) -> bool:
        return op["engine"] == "alu"

    return {
        "vector_removed": count(gone, vector),
        "scalar_removed": count(gone, scalar),
        "vector_added": count(new, vector),
        "net_vector": count(gone, vector) - count(new, vector),
        "net_non_shiftable": count(gone, fixed) - count(new, fixed),
        "net_scalar": count(gone, scalar) - count(new, scalar),
    }


def analyse(path: str) -> dict:
    """Everything the report prints for one scheduler JSON, as a plain dict."""
    with open(path) as fh:
        sched = json.load(fh)
    schedule = Schedule(sched)
    rep = analyze(sched)
    result = {
        "path": path,
        "cycles": sched.get("total_cycles"),
        "ssa_ops": len(sched["ssa_ops"]),
        "floor": _floor(rep),
    }

    classes: dict[str, dict] = defaultdict(lambda: {"ops": 0, "lowered": 0, "equivalents": 0.0, "ids": []})
    for item in redundant_ops(sched):
        op = item["op"]
        row = classes[site_label(op)]
        row["ops"] += 1
        lowered = bool(schedule.lowered_of.get(op["id"]))
        row["lowered"] += lowered
        row["equivalents"] += vector_equivalents(op) if lowered else 0.0
        row["ids"].append(op["id"])
    result["redundant"] = dict(sorted(classes.items()))

    def floor_after(cse: bool, xor: bool) -> tuple[dict, dict]:
        diff = removed_by_rewrite(sched, schedule, cse, xor)
        return diff, _floor(rep, diff["net_vector"], diff["net_non_shiftable"], diff["net_scalar"])

    result["redundant_totals"], result["floor_without_redundant"] = floor_after(cse=True, xor=False)

    xors: dict[str, dict] = defaultdict(lambda: {"sites": 0, "removable": 0, "ids": []})
    seen_inner: set[int] = set()
    for site in cancelling_xors(sched):
        inner_labels = sorted(site_label(i) for i in site["inner"])
        row = xors[f"{site_label(site['op'])}  <-  " + "  and  ".join(inner_labels)]
        row["sites"] += 1
        fresh = [i for i in site["removable"] if i["id"] not in seen_inner]
        seen_inner.update(i["id"] for i in fresh)
        row["removable"] += len(fresh)
        row["ids"].append(site["op"]["id"])
    result["cancelling_xors"] = dict(sorted(xors.items()))
    result["cancelling_xor_totals"], result["floor_without_cancelling_xors"] = floor_after(cse=False, xor=True)
    result["both_totals"], result["floor_without_both"] = floor_after(cse=True, xor=True)
    return result


def _floor_text(floor: dict) -> str:
    terms = ", ".join(f"{name} {value}" for name, value in floor["terms"].items())
    return (
        f"{floor['cycles']} ({'+'.join(floor['binding'])} binds; {terms}; "
        f"{floor['vector_op_equivalents']:.3f} vector-op equivalents)"
    )


def _diff_text(diff: dict) -> str:
    return (
        f"the rewrite removes {diff['vector_removed']} vector ops and {diff['scalar_removed']} scalar ops "
        f"and adds {diff['vector_added']} vector ops: net {diff['net_vector']} vector, {diff['net_scalar']} scalar"
    )


def render(result: dict, markdown: bool, show_ids: bool) -> list[str]:
    lines = [
        f"{'## ' if markdown else '=== '}{result['path']}",
        f"cycles {result['cycles']}, {result['ssa_ops']} SSA ops",
        "capacity floor: " + _floor_text(result["floor"]),
        "",
        "Redundant pure ops (same opcode, same operand values as an earlier op):",
    ]
    total_ops = 0
    total_eq = 0.0
    if markdown:
        lines += ["", "| Site | redundant ops | with a kernel op | vector-op equivalents |", "|---|---|---|---|"]
    for label, row in result["redundant"].items():
        total_ops += row["ops"]
        total_eq += row["equivalents"]
        if markdown:
            lines.append(f"| `{label}` | {row['ops']} | {row['lowered']} | {row['equivalents']:.3f} |")
        else:
            lines.append(
                f"  {label:<48} {row['ops']:>5} ops, {row['lowered']:>5} lowered, {row['equivalents']:>8.3f} veq"
            )
        if show_ids:
            lines.append(f"      ids: {row['ids'][:12]}{' ...' if len(row['ids']) > 12 else ''}")
    if not result["redundant"]:
        lines.append("  none")
    lines.append(f"  total: {total_ops} ops, {total_eq:.3f} vector-op equivalents")
    lines.append("  " + _diff_text(result["redundant_totals"]))
    lines.append("  capacity floor without them: " + _floor_text(result["floor_without_redundant"]))
    lines += ["", "XOR pairs that cancel, (x ^ k) ^ (y ^ k) or (x ^ B(c)) ^ B(t ^ c):"]
    if markdown:
        lines += ["", "| Site | outer XORs | inner vector XORs with no other reader |", "|---|---|---|"]
    for label, row in result["cancelling_xors"].items():
        if markdown:
            lines.append(f"| `{label}` | {row['sites']} | {row['removable']} |")
        else:
            lines.append(f"  {label}")
            lines.append(f"      {row['sites']} outer XORs, {row['removable']} inner vector XORs with no other reader")
        if show_ids:
            lines.append(f"      ids: {row['ids'][:12]}{' ...' if len(row['ids']) > 12 else ''}")
    if not result["cancelling_xors"]:
        lines.append("  none")
    lines.append("  " + _diff_text(result["cancelling_xor_totals"]))
    lines.append("  capacity floor without them: " + _floor_text(result["floor_without_cancelling_xors"]))
    lines += ["", "Both rewrites: " + _diff_text(result["both_totals"])]
    lines += ["Capacity floor without both: " + _floor_text(result["floor_without_both"]), ""]
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("schedules", nargs="+", help="scheduler output JSON files (--output-json)")
    parser.add_argument("--markdown", action="store_true", help="print Markdown tables")
    parser.add_argument("--ids", action="store_true", help="list the first SSA op ids of every class")
    parser.add_argument("--json", action="store_true", help="print the raw result as JSON")
    parser.add_argument(
        "--rewrite",
        metavar="OUT.json",
        help="write a copy of the (single) schedule with the rewrites applied to its SSA program, "
        "to prove with verification.ssa_equivalence",
    )
    parser.add_argument("--only", choices=["cse", "xor"], help="with --rewrite: apply only one of the two rewrites")
    args = parser.parse_args(argv)
    if args.rewrite:
        if len(args.schedules) != 1:
            parser.error("--rewrite takes exactly one schedule")
        with open(args.schedules[0]) as fh:
            sched = json.load(fh)
        rewritten = rewrite(sched, cse=args.only != "xor", xor=args.only != "cse")
        with open(args.rewrite, "w") as fh:
            json.dump(rewritten, fh)
        print(f"{len(sched['ssa_ops'])} SSA ops -> {len(rewritten['ssa_ops'])}; wrote {args.rewrite}")
        return 0
    results = [analyse(path) for path in args.schedules]
    if args.json:
        json.dump(results, sys.stdout, indent=1)
        print()
        return 0
    for result in results:
        print("\n".join(render(result, args.markdown, args.ids)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
