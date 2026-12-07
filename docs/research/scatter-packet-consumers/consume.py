"""Lower shared-predicate packet selections through a restore-backed memory bank."""

from route_replay import check


def stores(addr, fields):
    return [{"store": [["store", addr + i, fields[i]], ["store", addr + i + 1, fields[i + 1]]]} for i in range(0, 8, 2)]


def consume(
    staged,
    tape,
    ssa,
    bank_offset,
    extra,
    setup,
    before,
    after,
    groups,
    load_pointer,
    first,
    last,
    overwrite,
    restore,
    *,
    bank_saved=False,
    uniform_sink=False,
    late_setup=False,
    pointer_fields=4,
    relayout=None,
):
    # Scratch operands at and above Extra's base are symbolic until place().
    body = [{e: list(slots) for e, slots in bundle.items()} for bundle in staged]
    data = {o["id"]: o for o in ssa["ops"]}

    def physical(o):
        row = data[o["id"]]
        sl = row["slot"]
        return row["cycle"], row["engine"], [sl[0], *map(int, sl[1:])]

    def replace(o, new):
        t, e, old = physical(o)
        slots = body[t][e]
        check(slots.count(old) == 1, f"expected source slot {o['id']} {t} {old}")
        if new is None:
            slots.remove(old)
        else:
            slots[slots.index(old)] = new

    root = extra.reg(1)
    B = extra.reg()
    D = extra.reg()
    saved = [extra.reg(), extra.reg()]
    setup += [{"load": [["const", root, 4]]}, {"load": [["load", root, root]]}]
    for j in range(9 if uniform_sink else 16):
        setup.append({"flow": [["add_imm", (D if j >= 8 else B) + j % 8, root, bank_offset + j]]})
    if uniform_sink:
        check(bank_saved, "uniform sink requires integral producer restoration")
        setup.append({"valu": [["vbroadcast", D, D]]})
    coefficients = {}
    if pointer_fields in (1, 2):
        check(bank_saved and late_setup, "affine pointer fields require aligned producer")
        for k in (-4, -8) if pointer_fields == 1 else (-4,):
            scalar, vector = extra.reg(1), extra.reg()
            setup += [{"load": [["const", scalar, k & 0xFFFFFFFF]]}, {"valu": [["vbroadcast", vector, scalar]]}]
            coefficients[k] = vector
    elif pointer_fields != 4:
        raise ValueError("unsupported affine field count")
    if not bank_saved:
        setup.append({"load": [["vload", saved[0], B], ["vload", saved[1], D]]})
    restores = [{"store": [["vstore", B, saved[0]], ["vstore", D, saved[1]]]}]
    all_ops = ssa["ssa_ops"]

    def get(r, g, name=None):
        return [
            o
            for o in all_ops
            if o["source_info"]["round"] == r
            and o["source_info"]["phase"] == "tree_access"
            and o["source_info"]["group"] == g
            and (name is None or o["opcode"] == name)
        ]

    for g, parents, high, low_ptr, low in groups:
        packets = [extra.reg() for _ in range(8)]
        p5roots = get(5, g, "^")
        check(len(p5roots) == 8, "R5 root inventory")
        ptr = load_pointer[g]
        for i, o in enumerate(parents):
            t, e, sl = physical(o)
            ro = p5roots[i]
            rt, re, rx = physical(ro)
            check(rx[2] == sl[1] + 2, "R5 root word")
            replace(o, ["vload", packets[i], ptr + i])
            replace(ro, [rx[0], rx[1], packets[i] + 2, rx[3]])
        sels = get(6, g, "demanded_packet_select")
        cr = get(6, g, "^")
        ch = extra.reg()
        H = extra.reg()
        earliest = min(o["cycle"] for o in cr)
        check(high[1] < earliest, "high predicate not available")
        # Keep the memory bank transaction atomic relative to all original bundles.
        # Read the original predicate at the first removed select, where its version is live.
        gate = min(o["cycle"] for o in sels)
        stage = before[gate]
        stage += [{"flow": [["vselect", H, high[0], B, D]]}]
        stage += stores(B, [p + 1 for p in packets]) + stores(H, packets)
        stage += [{"load": [["vload", ch, B]]}]
        lanes = set()
        for parity, o in enumerate(sels):
            t, e, sl = physical(o)
            check(sl[2] == high[0], "R6 predicate differs")
            for i in range(parity, 8, 2):
                orig = physical(parents[i])[2][1]
                check((sl[3] + i, sl[4] + i) == (orig, orig + 1), "R6 child field binding")
                op = next(x for x in cr if physical(x)[2][2] == sl[1] + i)
                _, _, old = physical(op)
                replace(op, [old[0], old[1], ch + i, old[3]])
                lanes.add(i)
            replace(o, None)
        check(len(lanes) == 8, "R6 selection coverage")
        r7sel = get(7, g, "vselect")
        fs = get(7, g, "multiply_add")
        check(len(r7sel) == 1 and len(fs) == 2, "R7 shape")
        t, e, final = physical(fs[-1])
        check(final[2] == low[0] and final[1] == low_ptr and low[1] < t, "R7 target or low version")
        if pointer_fields in (1, 2):
            # Select the high half or apply its signed row stride directly.
            anchor = extra.reg()
            stage += stores(B, [p + 3 for p in packets])
            if pointer_fields == 2:
                stage += stores(H, [p + 5 for p in packets])
            stage += [{"load": [["vload", anchor, B]]}]
            if pointer_fields == 1:
                stage += [{"valu": [["multiply_add", anchor, high[0], coefficients[-8], anchor]]}]
            for o in r7sel + fs[:-1]:
                replace(o, None)
            replace(fs[-1], ["multiply_add", low_ptr, low[0], coefficients[-4], anchor])
            continue
        L = extra.reg()
        HL = extra.reg()
        before[t] += [{"flow": [["vselect", L, low[0], B, D]]}, {"flow": [["vselect", HL, low[0], H, D]]}]
        for o in r7sel + fs:
            replace(o, None)
        # Keep the buffered R7 transaction and its final reload after all reads
        # of the old destination from the source bundle.
        after[t] += (
            stores(B, [p + 3 for p in packets])
            + stores(H, [p + 5 for p in packets])
            + stores(L, [p + 4 for p in packets])
            + stores(HL, [p + 6 for p in packets])
        )
        after[t] += [{"load": [["vload", low_ptr, B]]}]
    if late_setup:
        check(bank_saved, "late setup requires producer-owned saved regions")
        first_transaction = min(t for t, bs in before.items() if bs)
        before[first_transaction][:0] = setup
    combined = [] if late_setup else list(setup)
    for t, b in enumerate(body):
        combined += before[t]
        if any(b.values()):
            combined.append(b)
        if t == first:
            combined += overwrite
        combined += after[t]
        if t == last:
            combined += restore
    if not bank_saved:
        combined += restores
    return relayout(combined, extra) if relayout else extra.place(combined)
