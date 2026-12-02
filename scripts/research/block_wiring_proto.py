"""Block wiring prototype on an exported CP-SAT model (docs/BLOCK_WIRING_SYMMETRY.md, PR #337).

    uv run python -m scripts.research.block_wiring_proto MODEL.pb GREEDY.json OUT.pb [--no-chain]

Each vector group is a **body** (everything forward-reachable from its value vload) reading two
**setup** addresses of its block: the load address (`p + 8g` read by the vload) and the store
address (read by the vstore). The prototype lets the model choose which block each body
processes:

* literals ``w_j_b`` with one block per body and one body per block (identity hinted);
* the fixed rows ``prec_raw_{vload_j}_{addr_j}`` / ``prec_raw_{vstore_j}_{saddr_j}`` are
  replaced by ``c(vload_j) >= c(addr_b) + 1`` and ``c(vstore_j) >= c(saddr_b) + 1`` enforced
  by ``w_j_b``;
* the scratch size rows of the address values (``live_size = c_read - c_def + 1``) become
  ``live_size >= c_read_j - c_def + 1`` enforced by ``w_j_b``: conservative, exact under the
  wiring the solve picks, so a solution is feasible for the real kernel after rewiring;
* the domains of corresponding body ops (same position in index order) are widened to their
  hull over all bodies (condition (i) of the proof review: nothing but wiring may tell bodies
  apart);
* the checked group rows (``group_sym_*``) are dropped and replaced by the anchor chain
  ``c(vload_0) <= c(vload_1) <= ...`` over ALL bodies (valid for the wired model by the
  automorphism argument; ``--no-chain`` leaves it out).

Superset: the identity wiring with the original domains is a solution of the wired model
whenever it is one of the original, so the wired optimum is <= the original optimum.

The prototype refuses an instance whose bodies are not opcode-for-opcode alike, or whose
address values have readers other than one vload or one vstore.
"""

from __future__ import annotations

import argparse
import json

from scripts.research.cpsat_proto_ops import drop_named_constraints, index_ops, load_model, save_model


def _vreg_id(name: str) -> int:
    return int(name[1:].split("_")[0])


def _reads(op: dict) -> list[int]:
    return [s["VReg"]["id"] for s in op["srcs"] if "VReg" in s]


def find_bodies(ssa: list[dict]) -> dict:
    """Per body j: vload, vstore, load-address op, store-address op, body op indices."""
    vloads = [i for i, o in enumerate(ssa) if o["opcode"] == "vload" and o.get("var_type") == "batch_data"]
    by_id = {o["id"]: i for i, o in enumerate(ssa)}
    readers: dict[int, list[int]] = {}
    for i, o in enumerate(ssa):
        for d in o["dep_ids"]:
            if d in by_id:
                readers.setdefault(by_id[d], []).append(i)
    reach = []
    for v in vloads:
        seen, stack = {v}, [v]
        while stack:
            x = stack.pop()
            for r in readers.get(x, []):
                if r not in seen:
                    seen.add(r)
                    stack.append(r)
        reach.append(seen)
    own = []
    for j, s in enumerate(reach):
        others = set().union(*(r for k, r in enumerate(reach) if k != j))
        own.append(sorted(s - others))
    bodies = []
    for j, v in enumerate(vloads):
        (addr,) = [by_id[d] for d in ssa[v]["dep_ids"]]
        stores = [i for i in own[j] if ssa[i]["opcode"] == "vstore"]
        if len(stores) != 1:
            raise SystemExit(f"body {j}: {len(stores)} vstores in its own ops")
        st = stores[0]
        saddr = [by_id[d] for d in ssa[st]["dep_ids"] if ssa[by_id[d]].get("var_type") == "address"]
        if len(saddr) != 1:
            raise SystemExit(f"body {j}: store address not found")
        for a, r in ((addr, v), (saddr[0], st)):
            if readers.get(a, []) != [r]:
                raise SystemExit(f"body {j}: address op {a} has readers {readers.get(a)}, want only {r}")
        bodies.append({"vload": v, "vstore": st, "addr": addr, "saddr": saddr[0], "ops": own[j]})
    sig = [[ssa[i]["opcode"] for i in b["ops"]] for b in bodies]
    for j in range(1, len(bodies)):
        if sig[j] != sig[0]:
            raise SystemExit(f"body {j} differs from body 0 ({len(sig[j])} vs {len(sig[0])} ops)")
    return {"bodies": bodies}


def _add_linear(m, name, terms, lo, hi, enforce=None):
    c = m.constraints.add()
    c.name = name
    for v, k in terms:
        c.linear.vars.append(v)
        c.linear.coeffs.append(k)
    c.linear.domain.extend([lo, hi])
    if enforce is not None:
        c.enforcement_literal.append(enforce)
    return c


def wire(model, ssa: list[dict], chain: bool) -> dict:
    info = find_bodies(ssa)
    bodies = info["bodies"]
    g = len(bodies)
    ops, names = index_ops(model)
    big = 2**62
    # 1. Wiring literals and the matching.
    w = [[None] * g for _ in range(g)]
    for j in range(g):
        for b in range(g):
            v = model.variables.add()
            v.name = f"w_{j}_{b}"
            v.domain.extend([0, 1])
            w[j][b] = len(model.variables) - 1
            model.solution_hint.vars.append(w[j][b])
            model.solution_hint.values.append(int(j == b))
    for j in range(g):
        c = model.constraints.add()
        c.name = f"wire_body_{j}"
        c.exactly_one.literals.extend(w[j])
        c = model.constraints.add()
        c.name = f"wire_block_{j}"
        c.exactly_one.literals.extend(w[b][j] for b in range(g))
    # 2. Address precedences, conditional on the wiring.
    drop = tuple(f"prec_raw_{b[r]}_{b[a]}" for b in bodies for r, a in (("vload", "addr"), ("vstore", "saddr")))
    dropped = drop_named_constraints(model, drop)
    for j, bj in enumerate(bodies):
        for b, bb in enumerate(bodies):
            for r, a in (("vload", "addr"), ("vstore", "saddr")):
                _add_linear(model, f"wire_prec_{j}_{b}_{r}", [(ops[bj[r]].c, 1), (ops[bb[a]].c, -1)], 1, big, w[j][b])
    # 3. Scratch size of each address value: >= read - def + 1 under the wiring.
    size_rows = 0
    for b, bb in enumerate(bodies):
        for r, a in (("vload", "addr"), ("vstore", "saddr")):
            did = _vreg_id(ssa[bb[a]]["dest"])
            nm = f"scratch_live_size_{did}"
            size_var = names.get(f"live_size_{did}")
            if size_var is None:
                continue
            size_rows += drop_named_constraints(model, (nm,))
            for j, bj in enumerate(bodies):
                # c_def + size - c_read_j >= 1
                _add_linear(
                    model,
                    f"wire_size_{did}_{j}",
                    [(ops[bb[a]].c, 1), (size_var, 1), (ops[bj[r]].c, -1)],
                    1,
                    big,
                    w[j][b],
                )
    # 4. Symmetric domains of corresponding body ops (hull over bodies).
    widened = 0
    for pos in range(len(bodies[0]["ops"])):
        idxs = [b["ops"][pos] for b in bodies]
        groups = [[ops[i].c for i in idxs], [ops[i].completion for i in idxs]]
        nl = len(ops[idxs[0]].lanes)
        groups += [[ops[i].lanes[k] if len(ops[i].lanes) > k else None for i in idxs] for k in range(nl)]
        for vs in groups:
            if any(v is None for v in vs):
                continue
            lo = min(model.variables[v].domain[0] for v in vs)
            hi = max(model.variables[v].domain[-1] for v in vs)
            for v in vs:
                d = model.variables[v].domain
                if d[0] != lo or d[-1] != hi or len(d) != 2:
                    widened += 1
                    del d[:]
                    d.extend([lo, hi])
    # 5. Ordering: drop checked group rows, chain the bodies' vloads.
    sym = drop_named_constraints(model, ("group_sym_",))
    if chain:
        for j in range(g - 1):
            _add_linear(
                model,
                f"wire_chain_{j}",
                [(ops[bodies[j + 1]["vload"]].c, 1), (ops[bodies[j]["vload"]].c, -1)],
                0,
                big,
            )
    return {
        "bodies": g,
        "body_ops": len(bodies[0]["ops"]),
        "wiring_literals": g * g,
        "dropped_prec_rows": dropped,
        "replaced_size_rows": size_rows,
        "widened_domains": widened,
        "dropped_group_sym_rows": sym,
        "chain_rows": g - 1 if chain else 0,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("model")
    ap.add_argument("greedy_json")
    ap.add_argument("out")
    ap.add_argument("--no-chain", action="store_true")
    a = ap.parse_args()
    m = load_model(a.model)
    ssa = json.load(open(a.greedy_json))["ssa_ops"]
    if len(ssa) != len(index_ops(m)[0]):
        raise SystemExit("op count of the greedy JSON differs from the model's c vars")
    report = wire(m, ssa, chain=not a.no_chain)
    save_model(m, a.out)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
