"""Verify a pooled resource deficit for the documented 895 rewrite grammar."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from solver.count_bounds.composed_resources import (
    Alternative,
    cover_problem,
    derive_credit,
    kernel_atoms,
    verify_credit,
    _sum,
)
from solver.count_bounds.providers import Setup, Work, solve


_SOURCE_SHA = "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23"
# Independently matched in the woven representation study on this exact tape.
_WOVEN = ("4:valu:0", "6:valu:1", "7:valu:0", "5:valu:1", "3:flow:0", "5:load:0", "6:load:0", "4:flow:0")
_SCALAR = ("7:valu:1", "8:valu:1")


def _key(op, instructions, allocation):
    number, width = op["dest"][1:].split("_")
    width = {"v": "Vector", "s": "Scalar"}[width]
    address = allocation[f"VReg {{ id: {number}, width: {width} }}"]
    cycle, engine = op["cycle"], op["engine"]
    opcode = {"select_choice": "vselect"}.get(op["opcode"], op["opcode"])
    matches = [i for i, slot in enumerate(instructions[cycle].get(engine, ())) if slot[:2] == [opcode, address]]
    if len(matches) != 1:
        raise ValueError(f"unmatched physical operation for SSA operation {op['id']}")
    return f"{cycle}:{engine}:{matches[0]}"


def grammar(kernel, source):
    instructions, allocation = kernel["instrs"], source["vreg_to_addr"]
    atoms = kernel_atoms(instructions)
    cohorts = defaultdict(list)
    for op in source["ssa_ops"]:
        region = op.get("region", {})
        key = (region.get("round"), region.get("group"), region.get("kind"))
        if key[1] is not None:
            cohorts[key].append(op)

    choices = [
        Alternative("startup:cp-woven", "constant layout", _WOVEN, Work(alu=14, load=2, flow=2)),
        Alternative("startup:woven", "constant layout", _WOVEN, Work(alu=15, load=1, flow=2)),
        Alternative("startup:scalar", "constant layout", _SCALAR, Work()),
    ]
    setups = (Setup("two-bit-round-5", Work(alu=2, valu=2, load=2)),)
    for group in range(kernel["batch_size"] // 8):
        region = cohorts[5, group, "tree_access:gather"]
        address = [op for op in region if op["opcode"] == "multiply_add"]
        if len(address) != 2:
            raise ValueError("round-five rebase changed")
        before, after = address
        high = [op for op in region if op["id"] in before["dep_ids"] and op["opcode"] == "vselect"]
        if before["id"] not in after["dep_ids"] or len(high) != 1:
            raise ValueError("round-five carry is not the documented two-bit chain")
        owns = tuple(_key(op, instructions, allocation) for op in (*high, before, after))
        choices.append(
            Alternative(f"address:{group}", "two-bit bias", owns, Work(valu=1, flow=3), ("two-bit-round-5",))
        )

    for rnd in (4, 6, 15):
        for group in range(kernel["batch_size"] // 8):
            region = cohorts[rnd, group, "node_xor"]
            arms = [op for op in region if op["engine"] == "alu" and op["opcode"] == "^"]
            mux = [op for op in region if op["opcode"] == "select_choice"]
            if len(arms) != 16 or len(mux) != 1 or not {op["id"] for op in arms} <= set(mux[0]["dep_ids"]):
                raise ValueError("child mux no longer owns two full input XOR arms")
            owns = tuple(_key(op, instructions, allocation) for op in (*arms, *mux))
            choices.append(Alternative(f"child:{rnd}:{group}", "optimistic child-first", owns, Work(alu=8)))
    return atoms, tuple(choices), setups


def route_pareto(atoms, alternatives, setups, horizon, *, baseline=None):
    """Best arithmetic point per constructor and hypothetical child FLOW cost."""
    if baseline is None:
        baseline = _sum(list(atoms.values())).resources()
    base_arith, base_load, base_store, base_flow = baseline
    children = tuple(row for row in alternatives if row.family == "optimistic child-first")
    carries = tuple(row for row in alternatives if row.family == "two-bit bias")

    def saved(row):
        previous = _sum([atoms[atom] for atom in row.owns]).resources()
        return tuple(a - b for a, b in zip(previous, row.work.resources()))

    setup_arith, setup_load, setup_store, setup_flow = setups[0].work.resources()
    carry_arith, carry_load, carry_store, carry_flow = saved(carries[0])
    child_arith, child_load, child_store, child_free_flow = saved(children[0])
    assert all(saved(row) == saved(carries[0]) for row in carries)
    assert all(saved(row) == saved(children[0]) for row in children)
    woven = tuple(row for row in alternatives if row.id in ("startup:cp-woven", "startup:woven"))
    scalar = next(row for row in alternatives if row.id == "startup:scalar")

    for child_flow in (0, 1, 2):
        for constructor in woven:
            credit = [a + b for a, b in zip(saved(constructor), saved(scalar))]
            candidates = []
            for kids in range(len(children) + 1):
                for addr in range(len(carries) + 1):
                    setup = bool(addr)
                    flow = (
                        base_flow
                        - credit[3]
                        + (child_flow - child_free_flow) * kids
                        - carry_flow * addr
                        + setup_flow * setup
                    )
                    loads = base_load - credit[1] - child_load * kids - carry_load * addr + setup_load * setup
                    stores = base_store - credit[2] - child_store * kids - carry_store * addr + setup_store * setup
                    if flow > horizon or loads > 2 * horizon or stores > 2 * horizon:
                        continue
                    arith = base_arith - credit[0] - child_arith * kids - carry_arith * addr + setup_arith * setup
                    candidates.append((arith, loads, stores, flow, kids, addr))
            if candidates:
                remaining, loads, stores, flow, kids, addr = min(candidates)
                yield {
                    "replacement_flow_per_child": child_flow,
                    "arith": remaining,
                    "load": loads,
                    "store": stores,
                    "flow": flow,
                    "children": kids,
                    "address": addr,
                    "constructor": constructor.id,
                    "uncovered_arith": max(0, remaining - 60 * horizon),
                }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--check", type=Path)
    parser.add_argument("--horizon", type=int, default=860)
    parser.add_argument(
        "--coissued-captures", type=Path, help="reprice disjoint alternatives against the pinned guarded paths"
    )
    args = parser.parse_args()
    raw = args.kernel.read_bytes()
    if hashlib.sha256(raw).hexdigest() != _SOURCE_SHA:
        raise ValueError("startup slot attribution requires the pinned graded tape")
    kernel = json.loads(raw)
    atoms, choices, setups = grammar(kernel, json.loads(args.ssa.read_text()))
    if args.check:
        certificates = json.loads(args.check.read_text())
    else:
        certificates = [derive_credit(atoms, choices, setups, price=price) for price in ((1, 0, 0, 0), (1, 0, 0, 4))]
        if args.out:
            args.out.write_text(json.dumps(certificates, indent=2) + "\n")
    for cert in certificates:
        print(json.dumps({"price": cert["price"], **verify_credit(atoms, choices, setups, cert, horizon=args.horizon)}))
    if not args.check:
        cover = solve(cover_problem(atoms, choices, setups), tie_limit=1)
        print(json.dumps({k: cover[k] for k in ("status", "objective", "objective_lower")}))
        for row in route_pareto(atoms, choices, setups, args.horizon):
            print(json.dumps(row))
    if args.coissued_captures:
        from scripts.research.coissued_guard_credit import receipt

        guarded = receipt(args.coissued_captures, args.horizon)
        for header, path in guarded["paths"].items():
            counts = path["executed"]
            baseline = tuple(counts[name] for name in ("arith", "load", "store", "flow"))
            for row in route_pareto(atoms, choices, setups, args.horizon, baseline=baseline):
                print(json.dumps({"coissued_header": header, **row}))


if __name__ == "__main__":
    main()
