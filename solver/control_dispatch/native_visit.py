"""Remove an actual shallow packet visit using its physical address as an indirect target."""

from collections import Counter, defaultdict
from copy import deepcopy
from ortools.sat.python import cp_model
import problem
from upstream.tests import frozen_problem as frozen
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from scripts.research.scratch_zero_uses import reads_writes
from solver.control_dispatch.native_visit_domain import require, check_domains


def scratch_writers(tape):
    writes = defaultdict(list)
    for cycle, bundle in enumerate(tape):
        for engine, slots in bundle.items():
            for slot in slots:
                for word in reads_writes(engine, slot)[1]:
                    writes[word].append(cycle)
    return writes


def packet_versions_reach(writes, region):
    """Require all four replaced scratch ports to see their designated writer.

    Reads within a bundle precede its writes. The allocated straight-line
    program separately rules out simultaneous writers at the producer cycle.
    """
    packet = region["packet"]
    load = region["vload"]
    select = region["select"]
    edges = [
        (packet + 2, load, region["root"]),
        (packet, load, select),
        (packet + 1, load, select),
        (region["selected"], select, region["child"]),
    ]
    return all(
        producer < reader and producer in writes.get(word, ()) and not any(producer < c < reader for c in writes[word])
        for word, producer, reader in edges
    )


def exclusive_packet_uses(tape, region):
    """Propagate a removed VLOAD's eight words, cutting the two replacement XOR ports.

    Scratch reads observe the prior bundle. A tainted memory address or a
    visible store rejects the site, including uses of otherwise unused lanes.
    """
    active = set()
    for t, bundle in enumerate(tape):
        updated = {}
        for e, slots in bundle.items():
            for slot in slots:
                op = slot[0]
                rs, ws = reads_writes(e, slot)
                if t == region["vload"] and e == "load" and slot[1:] == [region["packet"], region["addr"]]:
                    updated.update(dict.fromkeys(ws, True))
                    continue
                if (
                    t in (region["root"], region["child"])
                    and op == "^"
                    and slot[1:] == region["root_ports" if t == region["root"] else "child_ports"]
                ):
                    rs = [slot[3]]
                bad = bool(set(rs) & active)
                if bad and (e in ("load", "store") or not ws):
                    return False
                if e == "valu" and op != "vbroadcast" or e == "flow" and op == "vselect":
                    for l, w in enumerate(ws):
                        updated[w] = any(v in active for v in rs[l::8])
                else:
                    updated.update(dict.fromkeys(ws, bad))
        for w, bad in updated.items():
            if bad:
                active.add(w)
            else:
                active.discard(w)
    return True


def lower_visit(original, ssa, region):
    """Relocate packet-table sources, validate both domains, then materialize the CFG."""
    require(
        packet_versions_reach(scratch_writers(original), region),
        "packet field or select output has a different reaching writer",
    )
    require(region["guard"] < min(region["entry"], region["vload"]), "fallback must branch before packet load removal")
    require(exclusive_packet_uses(original, region), "unsupported region: taint(src, r)")
    layout = ScratchLayout(original, 1536)
    assign = {k: c.origin for k, c in layout.components.items()}

    def version(t, w):
        return next(i for i, v in enumerate(layout.words) if v == w and layout.born[i] <= 2 * t <= layout.last_read[i])

    # Locate three early contiguous record vectors; require the verified physical stores' address forms.
    defs = {int(o["dest"][1:].split("_")[0]): o for o in ssa["ssa_ops"] if o.get("dest")}
    actual = {o["id"]: o for o in ssa["ops"]}

    def val(o):
        op = o["opcode"]
        args = o["srcs"]
        if op == "const_choice":
            return ("const", args[0]["Imm"])
        if op == "load" and val(defs[args[0]["VReg"]["id"]]) == ("const", 5):
            return ("idx", 0)
        if op == "+":
            x, y = [val(defs[a["VReg"]["id"]]) for a in args]
            if x and y and x[0] == "idx" and y[0] == "const":
                return ("idx", x[1] + y[1])
        return None

    stores = {}
    for o in ssa["ssa_ops"]:
        if o["opcode"] != "vstore" or (o.get("source_info") or {}).get("phase") != "load_data":
            continue
        desc = val(defs[o["srcs"][0]["VReg"]["id"]])
        if desc in [("idx", 0), ("idx", 8), ("idx", 16)]:
            stores[desc[1]] = actual[o["id"]]
    require(len(stores) == 3, "unsupported region: len(stores) == 3")

    extended = set()

    def preserve(tick, words, until):
        result = []
        for word in words:
            v = version(tick, word)
            k = layout.root(v)
            component = layout.components[k]
            off = layout.offsets[v]
            if 2 * until > layout.last_read[v]:
                more = (1 << (2 * until + 1)) - (1 << (layout.last_read[v] + 1))
                require(not component.spans[off] & more, "a different tied version overlaps the extended value")
                component.spans[off] |= more
                extended.add(k)
            result.append(v)
        return result

    domains = []
    memories = (
        frozen.build_mem_image(frozen.Tree(10, [0] * 2047), frozen.Input([0] * 256, [0] * 256, 16)),
        problem.build_mem_image(problem.Tree(10, [0] * 2047), problem.Input([0] * 256, [0] * 256, 16)),
    )
    for mem in memories:
        domains.append(
            check_domains(
                original,
                mem[: mem[4]],
                mem[5],
                region["vload"],
                region["addr"],
                {(op["cycle"], off) for off, op in stores.items()},
            )
        )
    table_versions = []
    for offset, op in sorted(stores.items()):
        first = int(op["slot"][2])
        table_versions.extend(preserve(op["cycle"], range(first, first + 8), region["child"]))
    bit_version = preserve(region["select"], [region["bit"]], region["decision"])[0]
    preserve(region["vload"], [region["addr"]], region["entry"])
    high = max(x.origin + x.width for x in layout.components.values())
    for k in sorted(extended):
        assign[k] = high
        high += layout.components[k].width
    if high + 5 > 1536:
        assign = allocate(layout, 1531, repack_one=True)
    used = max(assign[k] + c.width for k, c in layout.components.items())

    def physical(v):
        return assign[layout.root(v)] + layout.offsets[v]

    table = [physical(v) for v in table_versions]
    bit = physical(bit_version)
    tape = layout.lower(assign)
    verified = verify_versions(original, tape, 1536, 1536)
    begin = region["entry"]
    body = begin + 2
    child_branch = region["decision"]
    ret = region["return"]
    require(
        begin + 1 <= region["root"] and region["root"] < child_branch < region["child"],
        'unsupported region: begin + 1 <= r["root"] and r["root"] < child_branch < r["child"]',
    )

    def position(c, e, op, ports):
        return next(i for i, z in enumerate(original[c][e]) if z == [op, *ports])

    rootpos = position(region["root"], "alu", "^", region["root_ports"])
    childpos = position(region["child"], "alu", "^", region["child_ports"])
    loadpos = position(region["vload"], "load", "vload", [region["packet"], region["addr"]])
    addr = tape[region["vload"]]["load"][loadpos][2]
    tape[region["vload"]]["load"].pop(loadpos)
    main = deepcopy(tape)
    main[-1]["flow"] = [["halt"]]
    main[begin]["flow"] = [["jump_indirect", addr]]
    shapes = (7 + 2047, 8 + 2047)
    limit = max(shapes) + 3 * 7 + 1
    require(len(main) < min(shapes), "unsupported region: len(main) < min(shapes)")
    main.extend([{} for _ in range(limit - len(main))])
    stride = ret - body + 1

    def target(q, b):
        return limit + (2 * q + b) * stride

    sel = original[region["select"]]["flow"][0]
    offset = region["selected"] - sel[1]
    yes = sel[3] + offset - region["packet"]
    no = sel[4] + offset - region["packet"]
    require({yes, no} == {0, 1}, "unsupported region: {yes, no} == {0, 1}")
    for q in range(8):
        for base in shapes:
            entry = base + 3 * q
            bundle = deepcopy(tape[begin + 1])
            require(not bundle.get("flow"), 'unsupported region: not bundle.get("flow")')
            if region["root"] == begin + 1:
                bundle["alu"][rootpos][2] = table[3 * q + 2]
            bundle["flow"] = [["jump", target(q, 0)]]
            require(not main[entry], "unsupported region: not main[entry]")
            main[entry] = bundle
        for b in (0, 1):
            block = deepcopy(tape[body : ret + 1])
            if region["root"] >= body:
                block[region["root"] - body]["alu"][rootpos][2] = table[3 * q + 2]
            block[region["child"] - body]["alu"][childpos][2] = table[3 * q + (yes if b else no)]
            block[child_branch - body]["flow"] = [["cond_jump", bit, target(q, 1) + child_branch - body + 1]]
            block[-1]["flow"] = [["jump", ret + 1]]
            main.extend(block)
    # The raw PC operand only has the proved physical range on the two declared
    # header layouts. An alternate indices pointer uses the original recolored tail.
    ref_tape = layout.lower(assign)
    header = next(s for s in ref_tape[0]["load"] if s[0] == "vload")
    # Every initial scratch word is zero. A cycle-zero VLOAD therefore reads
    # the header regardless of which initially-zero scratch address it names.
    forest, idx, values = (header[1] + n for n in (4, 5, 6))
    nodes, batch = header[1] + 1, header[1] + 2
    guard = region["guard"]
    require(guard < begin and not main[guard].get("flow"), "layout guard requires a free FLOW slot before dispatch")
    t8, c8 = next(
        (i, slot[1])
        for i, b in enumerate(ref_tape[:guard])
        for slot in b.get("load", [])
        if slot[0] == "const" and slot[2] == 8
    )
    one = next(slot[1] for slot in ref_tape[0]["valu"] if slot[0] == "==" and slot[2] == slot[3])
    reg = used
    used += 5
    require(used <= 1536, "layout guard exceeds scratch")
    # Find a paid ALU slot while each original input version is still available.
    # In-place intermediates are tracked by their latest definition.
    schedule = [
        ["+", reg, forest, nodes],
        ["+", reg + 1, idx, batch],
        ["^", reg, reg, idx],
        ["^", reg + 1, reg + 1, values],
        ["|", reg + 2, reg, reg + 1],
        ["-", reg + 3, c8, forest],
        ["<", reg + 3, one, reg + 3],
        ["|", reg + 4, reg + 3, reg + 2],
    ]
    ready = {w: 1 for w in (forest, idx, values, nodes, batch, one)}
    ready[c8] = t8 + 1
    deadline = {
        w: next(
            (
                c
                for c in range(start, guard)
                if any(w in reads_writes(e, x)[1] for e, zz in ref_tape[c].items() for x in zz)
            ),
            guard - 1,
        )
        for w, start in ready.items()
    }
    for op in schedule:
        _, dest, left, right = op
        low = max(ready[left], ready[right])
        high = min(deadline.get(left, guard - 1), deadline.get(right, guard - 1))
        cy = next(c for c in range(low, high + 1) if len(main[c].get("alu", [])) < 12)
        main[cy].setdefault("alu", []).append(op)
        ready[dest] = cy + 1
    require(ready[reg + 4] <= guard, "layout predicate misses its branch")
    main[guard]["flow"] = [["cond_jump", reg + 4, len(main)]]
    main.extend(deepcopy(ref_tape[guard + 1 :]))
    return main, dict(
        guard=guard,
        domains=domains,
        entry=begin,
        child_branch=child_branch,
        rejoin=ret,
        table=table,
        peak=used,
        verified_reaching_operands=verified,
        static_bundles=len(main),
    )


def matched_sites(ssa, tape):
    """Match each parent XOR to the later child XOR through its actual packet row."""
    placed = {o["id"]: o for o in ssa["ops"]}
    defs = {int(o["dest"][1:].split("_")[0]): o for o in ssa["ssa_ops"] if o.get("dest")}
    ls = {int(k): v for k, v in ssa["vector_group_lanes"].items()}
    owner = {v: k for k, words in ls.items() for v in words}
    writes = scratch_writers(tape)

    def operands(o):
        return [s["VReg"]["id"] for s in o.get("srcs", []) if "VReg" in s]

    def root(v):
        return defs.get(v) or defs.get(owner.get(v))

    groups = defaultdict(list)
    for o in ssa["ssa_ops"]:
        i = o.get("source_info") or {}
        if i.get("phase") == "tree_access" and i.get("round") in (14, 15):
            groups[i["round"], i["group"]].append(o)

    def lastdef(word, cut):
        return max((c + 1 for c in writes[word] if c < cut), default=0)

    def lastslot(o):
        p = placed[o["id"]]
        return p["cycle"], list(map(int, p["slot"][1:]))

    fholes = [c for c, r in enumerate(tape) if not r.get("flow")]
    rows = []
    for g in sorted(g for rnd, g in groups if rnd == 14 and g is not None):
        rows14 = [o for o in groups[14, g] if o["opcode"] == "^"]
        rows15 = [o for o in groups[15, g] if o["opcode"] == "^"]
        if len(rows14) != 8 or len(rows15) != 8:
            continue
        for lane in range(8):
            xor14 = rows14[lane]
            vload = root(operands(xor14)[0])

            def matched(x):
                first = operands(x)[0]
                parent = owner.get(first)
                if parent not in defs or defs[parent]["opcode"] != "demanded_packet_select":
                    return False
                idx = ls[parent].index(first)
                return defs[operands(defs[parent])[1 + idx // 2]]["id"] == vload["id"]

            if vload is None or vload["opcode"] != "vload":
                continue
            matches = [x for x in rows15 if matched(x)]
            if len(matches) != 1:
                continue
            xor15 = matches[0]
            sel = root(operands(xor15)[0])
            require(
                sel["opcode"] == "demanded_packet_select",
                'unsupported region: sel["opcode"] == "demanded_packet_select"',
            )
            if any(op["id"] not in placed for op in (vload, sel, xor14, xor15)):
                continue
            u, a = lastslot(vload)
            rx, rxports = lastslot(xor14)
            ss, sp = lastslot(sel)
            cx, cxp = lastslot(xor15)
            packet, addr = a
            sd, sc, yes, no = sp
            offsets = [i for i in range(8) if {yes + i, no + i} == {packet, packet + 1}]
            if len(offsets) != 1:
                continue
            sl = offsets[0]
            bit = sc + sl
            st = lastdef(addr, u)
            finish = min(rx - 1, next((c for c in writes[addr] if c >= u), rx - 1))
            bdec = [c for c in fholes if st <= c <= finish]
            stem = [c for c in bdec if c + 1 in fholes]
            cb = [c for c in fholes if lastdef(bit, ss) <= c < cx]
            if not stem or not cb:
                continue
            if rxports[1] != packet + 2 or cxp[1] != sd + sl:
                continue
            row = dict(
                g=g,
                lane=lane,
                vload=u,
                packet=packet,
                addr=addr,
                root=rx,
                root_ports=rxports,
                select=ss,
                selected=sd + sl,
                child=cx,
                child_ports=cxp,
                bit=bit,
                addrready=st,
                addrend=finish,
                branch=bdec,
                adjacent=stem,
                childbranch=cb,
            )
            if packet_versions_reach(writes, row):
                rows.append(row)
    return rows


def select_and_lower(ssa, tape, *, load_price=0, deterministic_budget=1.0):
    """Select the incumbent or a guarded packet visit under fixed 883-style issue.

    Prices are scalar arithmetic or FLOW slots per retired mandatory LOAD.
    The guard costs eight scalar ALU, while entry, case, return and termination
    use six FLOW. Ties preserve the unmodified tape.
    """
    if ssa.get("schema") == "native-visit-binding-v1":
        ssa = {**ssa, "ssa_ops": ssa["source_ops"], "ops": ssa["physical_ports"]}
    shape = ssa["run_options"]
    if (shape.get("forest_height"), shape.get("batch_size"), shape.get("rounds")) != (10, 256, 16):
        return tape, {"selected": False, "reason": "unsupported benchmark shape"}
    if any(f[0] not in ("add_imm", "select", "vselect") for b in tape for f in b.get("flow", [])):
        return tape, {"selected": False, "reason": "requires straight-line tape"}
    ops = Counter((o["cycle"], o["engine"], tuple(map(str, o["slot"]))) for o in ssa["ops"])
    binary = Counter((c, e, tuple(map(str, slot))) for c, b in enumerate(tape) for e, ss in b.items() for slot in ss)
    if ops != binary:
        raise ValueError("placed SSA does not match every original machine slot")
    packet = next((p for p in shape.get("packet_records", []) if p["depth"] == 3), None)
    if not packet or packet.get("fields") != [2, 0, 1] or packet.get("offset") != 0:
        return tape, {"selected": False, "reason": "requires the three-word shallow packet table"}
    holes = [i for i, b in enumerate(tape) if not b.get("flow")]
    offers = []
    for r in matched_sites(ssa, tape):
        if not exclusive_packet_uses(tape, r):
            continue
        for entry in r["adjacent"]:
            guards = [z for z in holes if 7 < z < min(entry, r["vload"])]
            returns = [z for z in holes if r["child"] <= z < len(tape) - 1]
            if not guards or not returns:
                continue
            for decision in r["childbranch"]:
                if not r["root"] < decision < r["child"]:
                    continue
                offers.append(r | dict(entry=entry, decision=decision, guard=max(guards), **{"return": min(returns)}))
    m = cp_model.CpModel()
    original = m.new_bool_var("keep_original")
    candidates = [m.new_bool_var(f"visit_{r['g']}_{r['lane']}_{r['entry']}_{r['decision']}") for r in offers]
    m.add_exactly_one([original, *candidates])
    # Within the same execution price, minimize the physical case image and the
    # fallback suffix length. The horizon dominates all possible static images.
    image_bound = 32 * len(tape) + 5000
    m.minimize(
        sum(
            x * ((14 - load_price) * image_bound + 16 * (r["return"] - r["entry"] - 1) + len(tape) - r["guard"] - 1)
            for x, r in zip(candidates, offers)
        )
    )
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_deterministic_time = deterministic_budget
    rejected = 0
    spent = 0
    while True:
        solver.parameters.max_deterministic_time = max(0, deterministic_budget - spent)
        status = solver.solve(m)
        spent += solver.response_proto.deterministic_time
        report = dict(
            status=solver.status_name(status),
            deterministic_time=spent,
            priced_offers=len(offers),
            rejected=rejected,
            load_price=load_price,
        )
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE) or solver.value(original):
            return tape, report | dict(selected=False)
        k = next(i for i, x in enumerate(candidates) if solver.value(x))
        try:
            out, receipt = lower_visit(tape, ssa, offers[k])
        except (ValueError, AssertionError, StopIteration):
            m.add(candidates[k] == 0)
            rejected += 1
            continue
        return out, report | dict(selected=True, region=offers[k], **receipt)
