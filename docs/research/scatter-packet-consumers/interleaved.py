"""Lower the restored two-depth packet tables against actual native branch ports."""

from collections import defaultdict, Counter
from scripts.inspect_schedule import Schedule, slot_effects
from scripts.research.scratch_version_layout import ScratchLayout, verify_versions
from route_replay import check
from scripts.research.scratch_reuse_distance import trace
from discover import register


DEFAULT_PARAMS = (71, 4, 16, 24, -40, 40)


def check_layout(layout, params=DEFAULT_PARAMS):
    a, delta, sx, sy, kx, ky = params
    for r in range(32):
        h0, h1, h2 = (int(b) for b in f"{7 - r // 4:03b}")
        h3, h4 = (int(b) for b in f"{3 - r % 4:02b}")
        p3 = a + delta * h0 + (-sy if h1 else -sx) * (-2 + h2)
        p5 = p3 + (-ky if h3 else -kx) * (-2 + h4)
        check(layout.d3[r // 4] == p3 and layout.d5[r] == p5, "row-coordinate mismatch")


def mark(ssa, stage):
    sched = Schedule(ssa)
    ports = defaultdict(list)
    definitions = {v["dest"]: v for v in ssa["ssa_ops"]}

    def definition(src):
        identifier, width = register(src)
        return definitions[f"v{identifier}_{width[0]}"]

    parents = defaultdict(list)
    for item in ssa["ssa_ops"]:
        group = item.get("region", {}).get("group")
        info = item["source_info"]
        if info["round"] in (3, 5, 14) and info["phase"] == "tree_access" and item["opcode"] == "vload":
            check(len(item["dep_ids"]) == 1, "multiple gather pointer definitions")
            parents[group, info["round"]].append(item["dep_ids"][0])
    for group in range(32):
        for rnd in (3, 5, 14):
            matches = parents[group, rnd]
            check(len(matches) == 8 and len(set(matches)) == 1, "eight gather consumers must share address producer")

    for n, row in enumerate(sched.lowered):
        sid, _ = sched.owner[n]
        if sid is None:
            continue
        op = sched.ssa[sid]
        info = op["source_info"] or {}
        r = info.get("round")
        if not (
            (r in (0, 1, 2, 3, 4, 11, 12, 13) and info.get("phase") == "branch" and op["opcode"] == "&")
            or (r in (3, 5, 14) and info.get("phase") == "tree_access" and op["opcode"] == "multiply_add")
        ):
            continue
        g = op["region"]["group"]
        if op["opcode"] == "&":
            raw, one = map(definition, op["srcs"])
            check(
                raw["opcode"] == "^"
                and raw["region"]["group"] == g
                and raw["region"]["round"] == r
                and raw["source_info"]["phase"] == "hash",
                "wrong raw lazy hash binding",
            )
            check(one["opcode"] == "==" and one["srcs"][0] == one["srcs"][1], "hash decision must mask by one")
        elif sid != parents[g, r][0]:
            continue
        sl = [row["slot"][0], *map(int, row["slot"][1:])]
        slots = stage[row["cycle"]][row["engine"]]
        check(slots.count(sl) == 1, f"unmatched native consumer {sid} {sl}")
        ports[op["region"]["group"], r, op["opcode"]].append((sid, slots[slots.index(sl)]))
    return ports


def dce(code):
    live = set()
    result = []
    removed = Counter()
    for b in reversed(code):
        reads = set()
        writes = set()
        out = {}
        for e, ss in b.items():
            row = []
            for op in ss:
                w, r = slot_effects(e, op)
                dest = {k for a, n in w for k in range(a, a + n)}
                if (
                    (
                        e in ("alu", "valu")
                        or e == "flow"
                        and op[0] in ("add_imm", "select", "vselect")
                        or e == "load"
                        and op[0] == "const"
                    )
                    and not live & dest
                    and op[0] not in ("//", "%", "cdiv")
                ):
                    removed[e, op[0]] += 1
                    continue
                row.append(op)
                writes.update(dest)
                reads.update(k for a, n in r for k in range(a, a + n))
            if row:
                out[e] = row
        if out:
            result.append(out)
        live = (live - writes) | reads
    return result[::-1], removed


def rewrite(code, extra, ports, retained, params=DEFAULT_PARAMS):
    a, delta, sx, sy, kx, ky = params
    ids = {id(sl): (t, e, i) for t, b in enumerate(code) for e, ss in b.items() for i, sl in enumerate(ss)}
    finals = {}
    for g in range(32):
        for r in (3, 5, 14):
            ((_, sl),) = ports[g, r, "multiply_add"]
            finals[g, r] = ids[id(sl)]
    # Give each P3 result a distinct scratch component so that the new,
    # potentially later R5 address consumes exactly its original P3 version.
    size = extra.next
    layout = ScratchLayout(code, size)
    bases = {r: c.origin for r, c in layout.components.items()}
    roots = set()
    d3_sites = {finals[g, 3] for g in range(32)}
    for t, e, sl, args in layout.slots:
        if ids[id(sl)] in d3_sites:
            roots.add(layout.root(next(v for field, v, _ in args if field == 1)))
    for root in sorted(roots):
        bases[root] = extra.reg(layout.components[root].width)
    body = layout.lower(bases)
    verify_versions(code, body, size, extra.next)
    before = defaultdict(list)
    after = defaultdict(list)
    setup = []

    def block(e, *ops):
        return {e: list(ops)}

    tree = extra.reg(1)
    setup += [block("load", ["const", tree, 4]), block("load", ["load", tree, tree])]
    vec = {}
    for k in (a, a + delta, -sx, -sy, -kx, -ky, -2):
        s = extra.reg(1)
        v = extra.reg()
        vec[k] = v
        if k in (a, a + delta):
            setup.append(block("flow", ["add_imm", s, tree, k]))
        else:
            setup.append(block("load", ["const", s, k & 0xFFFFFFFF]))
        setup.append(block("valu", ["vbroadcast", v, s]))

    def locate(site):
        t, e, i = site
        return body[t][e][i]

    def bits(g, r):
        sites = [ids[id(sl)] for _, sl in ports[g, r, "&"]]
        rows = sorted([(t, e, locate((t, e, i))) for t, e, i in sites], key=lambda p: p[2][1])
        lanes = [(t, sl[1] + k) for t, e, sl in rows for k in range(8 if e == "valu" else 1)]
        base = lanes[0][1]
        stop = max(t for t, _ in lanes)
        check([word for _, word in lanes] == list(range(base, base + 8)), "noncontiguous masked bit")
        for t, word in lanes:
            for date in range(t + 1, stop + 1):
                check(
                    all(
                        not (a <= word < a + n)
                        for e, ss in body[date].items()
                        for op in ss
                        for a, n in slot_effects(e, op)[0]
                    ),
                    "masked lane overwritten",
                )
        return base, stop, rows

    for g in range(32):
        for r, rs in [(3, (0, 1, 2)), (14, (11, 12, 13)), (5, (3, 4))]:
            use = finals[g, r]
            t, e, i = use
            f = locate(use)
            if r != 5:
                x, tx, _ = bits(g, rs[0])
                y, ty, _ = bits(g, rs[1])
                base = extra.reg()
                scale = extra.reg()
                check(max(tx, ty) < t, "early coordinate decisions not ready")
                after[tx].append(block("flow", ["vselect", base, x, vec[a + delta], vec[a]]))
                after[ty].append(block("flow", ["vselect", scale, y, vec[-sy], vec[-sx]]))
            else:
                x, tx, _ = bits(g, rs[0])
                scale = extra.reg()
                check(tx < t, "R5 high digit not ready")
                after[tx].append(block("flow", ["vselect", scale, x, vec[-ky], vec[-kx]]))
                p3 = finals[g, 3]
                base = locate(p3)[1]
                for date in range(p3[0] + 1, t):
                    check(
                        all(
                            a + n <= base or base + 8 <= a
                            for e2, ss in body[date].items()
                            for v in ss
                            for a, n in slot_effects(e2, v)[0]
                        ),
                        "P3 overwritten before R5",
                    )
            _, last, rows = bits(g, rs[-1])
            signed = extra.reg()
            lo = rows[0][2][1]
            check(last < t, "signed digit not ready")
            for date, eng, sl in rows:
                lane = sl[1] - lo
                before[date].append(block(eng, ["|", signed + lane, sl[2], vec[-2] + lane]))
            body[t][e][i] = ["multiply_add", f[1], signed, scale, base]
    result = list(setup)
    for t, b in enumerate(body):
        result.extend(before[t])
        if any(b.values()):
            result.append(b)
        result.extend(after[t])
    cleaned, removed = dce(result)
    alive = {id(slot) for bundle in cleaned for ops in bundle.values() for slot in ops}
    kept = [[locate(ids[id(slot)]) for slot in group] for group in retained]
    mask_report = {}
    for rnd in (0, 1, 2, 3, 4, 11, 12, 13):
        calls = [ids[id(s)] for group in range(32) for _, s in ports[group, rnd, "&"]]
        mask_report[rnd] = sum((8 if e == "valu" else 1) for t, e, i in calls if id(body[t][e][i]) in alive)
    latent = {}
    for rnd in (2, 4, 13):
        for g in range(32):
            for _, old in ports[g, rnd, "&"]:
                site = ids[id(old)]
                mark = id(locate(site))
                if mark in alive:
                    latent[mark] = (rnd, g)
    issues, _, _, _, operands = trace(cleaned, scratch_size=extra.next)
    operands = iter(operands)
    witnesses = defaultdict(set)
    for issue in issues:
        for _, _ in slot_effects(issue.engine, issue.slot)[1]:
            words = next(operands)
            for writer, _ in words:
                if writer >= 0 and id(issues[writer].slot) in latent:
                    g = latent[id(issues[writer].slot)]
                    witnesses[g].add((issue.tick, issue.engine, tuple(issue.slot)))
    facts = {
        "retained_original_mask_lanes": mask_report,
        "additional_mask_consumers": {f"round{r}-group{g}": sorted(rows) for (r, g), rows in sorted(witnesses.items())},
        "dead_instructions": {f"{e}.{op}": n for (e, op), n in sorted(removed.items())},
    }
    return cleaned, facts, kept


def study():
    import argparse
    import gzip
    import json
    from pathlib import Path

    from aligned import summarize
    from compact import schedule
    from full import build
    from replay import wire
    from scripts.research import native_d3_d5_interleaved

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--write-joint", type=Path)
    args = parser.parse_args()
    for groups in ((), range(32)):
        body, cert = build(
            args.archive,
            aligned=True,
            slim=native_d3_d5_interleaved,
            stream_anchor=True,
            interleaved=True,
            d9_groups=groups,
        )
        for stage, tape in (("raw", body), ("strict", schedule(body))):
            print(json.dumps(summarize(f"native-r9-joint-{len(groups)}", stage, tape, cert)), flush=True)
        if groups and args.write_joint:
            with args.write_joint.open("xb") as out:
                out.write(gzip.compress(wire(body), mtime=0))


if __name__ == "__main__":
    study()
