"""Count retained full instructions after cutting actual physical pointer definitions."""

from collections import Counter
from itertools import groupby

from scripts.research.scratch_order_cut import decode


def issue_cost(code, packs, groups):
    ops = decode(code, split_binary=False)
    vector_fmas = (op.index for op in ops if op.engine == "valu" and op.slot[0] == "multiply_add")
    pack_issue = dict(zip(packs, vector_fmas, strict=True))
    writers = {}
    parents = {}
    sources = {}
    store_roots = []
    for _, row in groupby(ops, key=lambda op: op.cycle):
        pending = {}
        for op in row:
            parents[op.index] = {writers[w] for w in op.reads if w in writers}
            if op.engine == "store":
                store_roots.append(op.index)
            if op.slot[0] in ("multiply_add", "vselect"):
                sources[op.index] = [tuple(writers.get(w + i) for i in range(8)) for w in op.slot[2:]]
            pending.update(dict.fromkeys(op.writes, op.index))
        writers.update(pending)

    def bit_operand(op_id, lane):
        if ops[op_id].slot[0] == "vselect":
            bit = sources[op_id][0][lane]
        else:
            (bit,) = [
                operand[lane]
                for operand in sources[op_id][:2]
                if operand[lane] is not None and ops[operand[lane]].slot[0] == "&"
            ]
        if bit is None or ops[bit].slot[0] != "&":
            raise ValueError("missing physical branch producer")
        return bit

    required_bits = {}
    for group in groups:
        final = pack_issue[group]
        required_bits[final] = set()
        for lane, high in enumerate(sources[final][2]):
            required_bits[final].update((bit_operand(final, lane), bit_operand(high, lane)))

    def price(mode):
        stack = list(store_roots)
        live = set()
        while stack:
            node = stack.pop()
            if node in live:
                continue
            live.add(node)
            if mode == "original" or node not in required_bits:
                stack.extend(parents[node])
            elif mode != "given":
                stack.extend(required_bits[node])
        charged = live if mode == "original" else live.difference(required_bits)
        work = Counter(ops[node].engine for node in charged)
        if mode == "registers":
            work["flow"] += 3 * len(groups)
        work["arithmetic_lanes"] = work["alu"] + 8 * work["valu"]
        return dict(sorted(work.items()))

    return {mode: price(mode) for mode in ("original", "given", "router", "registers")}
