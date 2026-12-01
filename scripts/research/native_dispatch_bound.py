"""Audit a fixed 895 emission's round-14 packet fanout and scoped FLOW row.

The input must be the paired compiler SSA and graded kernel. A source digest
binds the audit to the checked-in provenance; this does not prove an emitted
jump alternative or validate a changed program.
"""

import collections, hashlib, json, sys
from pathlib import Path

SSA_SHA = "fce038573bfec9b82705babd42e80711b374167608e3097f7bed659fdca941d1"
KERNEL_SHA = "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23"


def analyze(ssa_path, kernel_path):
    import z3

    raw = Path(ssa_path).read_bytes()
    kraw = Path(kernel_path).read_bytes()
    if (
        hashlib.sha256(raw).hexdigest() != SSA_SHA
        or hashlib.sha256(kraw).hexdigest() != KERNEL_SHA
    ):
        raise ValueError("unexpected SSA or kernel digest")
    data = json.loads(raw)
    instr = json.loads(kraw)["instrs"]
    ops = data["ssa_ops"]
    groups = collections.defaultdict(list)
    readers = collections.defaultdict(list)
    for op in ops:
        for s in op["srcs"]:
            if isinstance(s, dict) and "VReg" in s:
                readers[s["VReg"]["id"]].append(op)
        region = op.get("region") or {}
        if region.get("round") == 14 and region.get("kind") == "tree_access:gather":
            groups[region.get("group")].append(op)
    if set(groups) != set(range(32)):
        raise ValueError("not 32 packet groups")
    lanes = data["vector_group_lanes"]
    defs = {}

    def dest(op):
        return int(op["dest"][1:].split("_")[0])

    def sources(op):
        return [s["VReg"]["id"] for s in op["srcs"] if "VReg" in s]

    defs = {dest(o): o for o in ops if o.get("dest")}

    def const_one(v):
        op = defs.get(v)
        if not op:
            return False
        if op["opcode"] == "vbroadcast":
            return const_one(sources(op)[0])
        return op["opcode"] in ("const", "const_choice") and op["srcs"] == [{"Imm": 1}]

    def bit(v):
        op = defs.get(v)
        return bool(
            op and op["opcode"] == "&" and any(const_one(x) for x in sources(op))
        )

    def expression(v, env, cache):
        if v in env:
            return env[v]
        if v in cache:
            return cache[v]
        op = defs.get(v)
        if op is None:
            raise ValueError(f"missing vreg {v}")
        name = op["opcode"]
        src = op["srcs"]
        if name in ("const", "const_choice"):
            value = z3.BitVecVal(src[0]["Imm"], 32)
        elif name == "load":
            value = z3.BitVec(f"input_{v}", 32)
        elif name == "vbroadcast":
            value = expression(sources(op)[0], env, cache)
        elif name in ("+", "-", "multiply_add", "vselect"):
            xs = [expression(x, env, cache) for x in sources(op)]
            if name == "+":
                value = xs[0] + xs[1]
            elif name == "-":
                value = xs[0] - xs[1]
            elif name == "multiply_add":
                value = xs[0] * xs[1] + xs[2]
            else:
                value = z3.If(xs[0] != 0, xs[1], xs[2])
        else:
            raise ValueError(f"unsupported address operation {name}")
        cache[v] = value
        return value

    candidates = []
    for group, items in groups.items():
        selects = [
            o for o in items if o["engine"] == "flow" and o["opcode"] == "vselect"
        ]
        fmas = [
            o for o in items if o["engine"] == "valu" and o["opcode"] == "multiply_add"
        ]
        loads = [o for o in items if o["engine"] == "load" and o["opcode"] == "vload"]
        if (len(selects), len(fmas), len(loads)) != (3, 1, 8):
            raise ValueError(f"group {group}: unexpected cover")
        ids = {o["id"] for o in selects + [fmas[0]]}
        if any(
            not readers[dest(o)] or any(r["id"] not in ids for r in readers[dest(o)])
            for o in selects
        ):
            raise ValueError(f"group {group}: select output escapes the address cover")
        fma_lanes = lanes.get(str(dest(fmas[0])), [])
        if len(fma_lanes) != 8 or any(
            len(readers[v]) != 1 or readers[v][0] not in loads for v in fma_lanes
        ):
            raise ValueError(f"group {group}: address lanes have extra consumers")
        top = next((o for o in selects if dest(o) in sources(fmas[0])), None)
        leaves = [o for o in selects if o is not top]
        if (
            top is None
            or len(leaves) != 2
            or set(sources(top)[1:]) != {dest(o) for o in leaves}
        ):
            raise ValueError(f"group {group}: unexpected selector tree")
        bit_ids = [sources(top)[0], sources(leaves[0])[0], sources(fmas[0])[0]]
        if (
            sources(leaves[1])[0] != bit_ids[1]
            or len(set(bit_ids)) != 3
            or not all(bit(v) for v in bit_ids)
        ):
            raise ValueError(f"group {group}: selector bits not established")
        false_leaf = next(o for o in leaves if dest(o) == sources(top)[2])
        base_v = sources(false_leaf)[2]
        # Bind the common table base to the index-array pointer plus 245. This
        # describes addresses, not their stored values or lease lifetime.
        base_op = defs.get(base_v)
        base_src = sources(base_op) if base_op else []
        scalar_base = (
            defs.get(base_src[0])
            if base_op and base_op["opcode"] == "vbroadcast" and base_src
            else None
        )
        scalar_args = (
            sources(scalar_base) if scalar_base and scalar_base["opcode"] == "+" else []
        )
        if len(scalar_args) != 2:
            raise ValueError(f"group {group}: unknown table base")
        ptr, offset = scalar_args
        off = defs.get(offset)
        ptr_op = defs.get(ptr)
        if not (
            off
            and off["opcode"] in ("const", "const_choice")
            and off["srcs"] == [{"Imm": 245}]
            and ptr_op
            and ptr_op["opcode"] == "load"
        ):
            raise ValueError(f"group {group}: unknown index pointer")
        ptr_address = defs.get(sources(ptr_op)[0])
        if (
            not ptr_address
            or ptr_address["opcode"] not in ("const", "const_choice")
            or ptr_address["srcs"] != [{"Imm": 5}]
        ):
            raise ValueError(f"group {group}: index pointer is not header word 5")
        symbols = [z3.BitVec(f"group_{group}_bit_{i}", 32) for i in range(3)]
        env = dict(zip(bit_ids, symbols))
        cache = {}
        actual = expression(dest(fmas[0]), env, cache)
        base = expression(base_v, env, cache)
        want = base - 3 * (4 * symbols[0] + 2 * symbols[1] + symbols[2])
        solver = z3.SolverFor("QF_BV")
        solver.add(*(z3.Or(x == 0, x == 1) for x in symbols), actual != want)
        if solver.check() != z3.unsat:
            raise ValueError(f"group {group}: key/address identity not proved")
        fields = []
        load_by_address = {sources(o)[0]: o for o in loads}
        for address in fma_lanes:
            load = load_by_address[address]
            ls = lanes.get(str(dest(load)), [])
            if (
                len(ls) != 8
                or readers[dest(load)]
                or [i for i, v in enumerate(ls) if readers[v]] != [0, 1, 2]
            ):
                raise ValueError(f"group {group}: packet field liveness differs")
            expected = (14, 15, 15)
            for i in range(3):
                if not readers[ls[i]] or any(
                    (r.get("region") or {}).get("round") != expected[i]
                    for r in readers[ls[i]]
                ):
                    raise ValueError(f"group {group}: unexpected field consumer")
            fields.append(ls[:3])
        candidates.append(
            {
                "group": group,
                "bit_vregs": bit_ids,
                "base_vreg": base_v,
                "index_base_offset": 245,
                "record_offsets": [245 - 3 * k for k in range(8)],
                "address_op": fmas[0]["id"],
                "old_select_ops": [o["id"] for o in selects],
                "old_load_ops": [load_by_address[v]["id"] for v in fma_lanes],
                "field_vregs": fields,
            }
        )
    flow = collections.Counter(slot[0] for b in instr for slot in b.get("flow", []))
    if flow != {"vselect": 830, "add_imm": 16}:
        raise ValueError(f"unexpected control inventory: {flow}")
    return {
        "flow_baseline": sum(flow.values()),
        "groups": 32,
        "candidates": candidates,
        "per_group": {
            "removed_vselects_upper": 3,
            "old_vloads": 8,
            "live_packet_fields": 24,
            "required_indirects_two_lane": 4,
        },
        "row": "846 - 3*g + 4*g + 1[g>0]",
        "flow_at_4": 851,
        "max_groups_at_860": 13,
        "scope": "fixed remaining flow; two-lane per group; four indirect jumps per selected group; one unconditional shared rejoin when any group is selected",
    }


def optimistic_capacity(target=860):
    """Rank group counts in a *declared* hypothetical model, not the full kernel.

    No other FLOW work changes, each removed select really dies, and the
    implementation executes exactly four new indirect jumps per group plus
    one unconditional shared rejoin. Loads and fields ignore setup cost.
    These assumptions require a separately validated materializer.
    """
    from ortools.sat.python import cp_model

    if type(target) is not int or target < 0:
        raise ValueError("target must be a nonnegative integer")
    model = cp_model.CpModel()
    groups = [model.NewBoolVar(f"group.{i}") for i in range(32)]
    any_group = model.NewBoolVar("any.group")
    model.AddMaxEquality(any_group, groups)
    count = sum(groups)
    model.Add(846 - 3 * count + 4 * count + any_group <= target)
    model.Add(1684 - 8 * count <= 2 * target)
    model.Maximize(count)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status != cp_model.OPTIMAL:
        return {"status": solver.StatusName(status)}
    return {
        "status": "OPTIMAL",
        "max_groups": int(solver.Value(count)),
        "optimistic_loads_saved": 8 * int(solver.Value(count)),
        "not_a_compiler_choice_or_performance_witness": True,
    }


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "audit": analyze(sys.argv[1], sys.argv[2]),
                "optimistic_capacity": optimistic_capacity(),
            },
            indent=2,
        )
    )
