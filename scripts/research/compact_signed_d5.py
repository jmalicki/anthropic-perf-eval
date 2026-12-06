"""Check a compact D3/D5/D7 tile while keeping native direct child readout ports."""

import argparse
import ast
from itertools import product
import json
from pathlib import Path

TILE_WORDS = 64
PACKET_WIDTH = 8
ROOT_VIEWS = (-6, -5, -4)
ALL_ROWS = (1 << 16) - 1
MODES = ("fixed", "predicate", "lookup", "shifted", "shifted-two")


def available_predicates(max_ops):
    """Four chronological Boolean path bits and up to max_ops binary gates."""
    best = {
        0: (0, "0"),
        ALL_ROWS: (0, "1"),
        **{sum(1 << q for q in range(16) if q & (1 << i)): (0, f"b{6 - i}") for i in range(4)},
    }
    ops = {"&": int.__and__, "|": int.__or__, "^": int.__xor__}
    for cost in range(1, max_ops + 1):
        choices = list(best.items())
        for (a, (ca, ea)), (b, (cb, eb)) in product(choices, repeat=2):
            if ca + cb + 1 != cost:
                continue
            for op, evaluate in ops.items():
                best.setdefault(evaluate(a, b), (cost, f"({ea}{op}{eb})"))
    # Swapping the two root ports complements the selection for free.
    for value, (cost, form) in list(best.items()):
        reverse = value ^ ALL_ROWS
        if reverse not in best or best[reverse][0] > cost:
            best[reverse] = cost, f"!({form})"
    return best


def check_predicate(proof, mask, max_ops):
    if not isinstance(proof, (list, tuple)) or len(proof) != 2:
        raise ValueError("predicate mode requires a Boolean recipe")
    cost, expression = proof
    if type(cost) is not int or not 0 <= cost <= max_ops or not isinstance(expression, str):
        raise ValueError("predicate recipe exceeds its gate budget")
    complement = expression.startswith("!")
    formula = ast.parse(expression.removeprefix("!"), mode="eval").body
    atoms = {name: out for out, (_, name) in available_predicates(0).items() if not name.startswith("!")}
    ops = {ast.BitAnd: int.__and__, ast.BitOr: int.__or__, ast.BitXor: int.__xor__}

    def evaluate(node):
        if isinstance(node, ast.Name) and node.id in atoms:
            return atoms[node.id], 0
        if isinstance(node, ast.Constant) and type(node.value) is int and node.value in (0, 1):
            return atoms[str(node.value)], 0
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            left, left_cost = evaluate(node.left)
            right, right_cost = evaluate(node.right)
            return ops[type(node.op)](left, right), 1 + left_cost + right_cost
        raise ValueError("predicate recipe uses an unsupported Boolean gate")

    value, gates = evaluate(formula)
    if gates != cost or value ^ (ALL_ROWS if complement else 0) != mask:
        raise ValueError("predicate recipe disagrees with the reported gate cost or selector")


def solve(mode, budget, *, root_gates=0, adjacent_roots=False):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    base = model.new_int_var(-4, 56, "d3_origin")
    steps = [model.new_int_var(-30, 30, f"r5_step_{i}") for i in range(2)]
    payload = []

    def node_and_children(start, name, fields):
        for i, field in enumerate(fields):
            word = model.new_int_var(0, TILE_WORDS - 1, f"{name}_word_{i}")
            model.add(word == start + field)
            payload.append(word)

    for level, count in ((3, 1), (5, 4)):
        child = model.new_int_var_from_domain(cp_model.Domain.from_values((0, 6)), f"d{level}_left")
        root = model.new_int_var(0, 7, f"d{level}_root")
        fields = [root, child, child + 1]
        for i in range(count):
            start = base
            if level == 5:
                start = model.new_int_var(-4, 56, f"d5_origin_{i}")
                model.add(start == base + steps[i // 2] * (i % 2 - 2))
            node_and_children(start, f"d{level}_{i}", fields)

    origin = model.new_int_var_from_domain(cp_model.Domain.from_values(ROOT_VIEWS), "d7_origin")
    # A fixed child port at 6/7 keeps the existing overlapping VLOAD path.
    # Shift by the already-paid last address bit only in the shifted mode.
    delta = model.new_int_var(-4, 4, "d7_odd_shift")
    high_delta = model.new_int_var(-4, 4, "d7_high_shift")
    if mode != "shifted-two":
        model.add(high_delta == 0)
    if mode not in {"shifted", "shifted-two"}:
        model.add(delta == 0)
    else:
        model.add_forbidden_assignments([delta, high_delta], [(0, 0)])
    root_ports = [model.new_int_var(0, 5, f"d7_root_port_{i}") for i in range(2)]
    if adjacent_roots:
        model.add(root_ports[1] == root_ports[0] + 1)
    choice = [model.new_bool_var(f"d7_root_arm_{q}") for q in range(16)]
    masks = available_predicates(root_gates)
    if mode == "predicate":
        model.add_allowed_assignments(choice, [[(mask >> q) & 1 for q in range(16)] for mask in masks])
    elif mode in {"fixed", "shifted", "shifted-two"}:
        model.add(sum(choice) == 0)
    for q in range(16):
        address = 4 * q + origin + (q & 1) * delta + ((q >> 1) & 1) * high_delta
        # A full read may use dead words in the preceding quad. Every
        # repeated view also has to fit at the end of the final tile.
        model.add(address >= -6)
        model.add(address + PACKET_WIDTH <= TILE_WORDS)
        field = model.new_int_var(0, 5, f"d7_root_{q}")
        model.add(field == root_ports[1]).only_enforce_if(choice[q])
        model.add(field == root_ports[0]).only_enforce_if(choice[q].Not())
        node_and_children(address, f"d7_{q}", [field, 6, 7])
    model.add_all_different(payload)

    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = budget
    solver.parameters.num_workers = 1
    status = solver.solve(model)
    result = {
        "mode": mode,
        "root_gates": root_gates,
        "adjacent_roots": adjacent_roots,
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
    }
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return result
    selected = sum(solver.value(x) << q for q, x in enumerate(choice))
    result.update(
        d3_origin=solver.value(base),
        signed_steps=[solver.value(x) for x in steps],
        d7_origin=solver.value(origin),
        d7_odd_shift=solver.value(delta),
        d7_high_shift=solver.value(high_delta),
        root_ports=[solver.value(x) for x in root_ports],
        selector=f"{selected:04x}",
        predicate=masks.get(selected),
        # 5 records of three words followed by 16 triples.
        payload_words=[solver.value(x) for x in payload],
    )
    return result


def verify_layout(report):
    """Check independent expected node/child words on both full benchmark headers."""
    if report.get("status") not in {"OPTIMAL", "FEASIBLE"}:
        raise ValueError("expected a complete layout witness")
    words = report["payload_words"]
    if len(words) != 63 or not all(type(w) is int and 0 <= w < TILE_WORDS for w in words) or len(set(words)) != 63:
        raise ValueError("layout aliases distinct tree payloads")
    mode = report["mode"]
    adjacent = report.get("adjacent_roots", False)
    root_gates = report["root_gates"]
    d3 = report["d3_origin"]
    steps = report["signed_steps"]
    d7 = report["d7_origin"]
    roots = report["root_ports"]
    mask = int(report["selector"], 16)
    odd = report["d7_odd_shift"]
    high = report.get("d7_high_shift", 0)
    if mode not in MODES or type(adjacent) is not bool or type(root_gates) is not int or root_gates < 0:
        raise ValueError("invalid compact layout mode")
    if len(steps) != 2 or len(roots) != 2 or any(type(x) is not int for x in (d3, d7, odd, high, *steps, *roots)):
        raise ValueError("expected integer layout coordinates")
    if any(not -30 <= x <= 30 for x in steps) or d7 not in ROOT_VIEWS or any(not 0 <= x <= 5 for x in roots):
        raise ValueError("layout parameters exceed the modeled domains")
    if not 0 <= mask <= ALL_ROWS or adjacent and roots[1] != roots[0] + 1:
        raise ValueError("selector mask or adjacent root ports violate the requested mode")
    if mode in {"fixed", "shifted", "shifted-two"} and mask:
        raise ValueError("fixed-root mode requires one root port for all rows")
    if mode in {"shifted", "shifted-two"}:
        if (odd, high) == (0, 0) or not (-4 <= odd <= 4 and -4 <= high <= 4) or (mode == "shifted" and high):
            raise ValueError("address shifts violate the requested mode")
    elif odd or high:
        raise ValueError("address shifts require a shifted mode")
    if mode == "predicate":
        check_predicate(report.get("predicate"), mask, root_gates)

    starts = [d3, *(d3 + steps[h] * (l - 2) for h, l in product(range(2), repeat=2))]
    starts.extend(4 * q + d7 + (q & 1) * odd + ((q >> 1) & 1) * high for q in range(16))
    if any(not -4 <= start <= 56 for start in starts[:5]) or any(not -6 <= start <= 56 for start in starts[5:]):
        raise ValueError("packet read address exceeds the modeled domains")
    fields = [tuple(w - start for w in words[3 * i : 3 * i + 3]) for i, start in enumerate(starts)]
    if not all(
        all(0 <= offset < PACKET_WIDTH for offset in field) and field[1:] in ((0, 1), (6, 7)) for field in fields
    ):
        raise ValueError("payload violates the native demanded child port")
    if len(set(fields[1:5])) != 1:
        raise ValueError("D5 rows require common payload ports")
    if any(field[1:] != (6, 7) for field in fields[5:]):
        raise ValueError("D7 rows require child ports 6 and 7")
    if any(root != roots[(mask >> q) & 1] for q, (root, _, _) in enumerate(fields[-16:])):
        raise ValueError("D7 selector or root port disagrees with the actual payload")

    from scripts.research.core_guided_retiming import ExtendedHeader
    from verification.memory_alias import MemLayout

    checked = 0
    for layout in (MemLayout(), ExtendedHeader(10, 256, 16)):
        # Unique words stand in for arbitrary input node values. This catches
        # both wrong address computation and swaps of a child or parent role.
        memory = [-1 - i for i in range(layout.size)]
        for ancestor in range(8):
            positions = [(3, ancestor)]
            positions.extend((5, 4 * ancestor + (q ^ 3)) for q in range(4))
            positions.extend((7, 16 * ancestor + q) for q in range(16))
            base = layout.idx_p + TILE_WORDS * ancestor
            expected = []
            for i, (depth, q) in enumerate(positions):
                node = (1 << depth) - 1 + q
                triple = (node, 2 * node + 1, 2 * node + 2)
                expected.append(triple)
                for word, value in zip(words[3 * i : 3 * i + 3], triple, strict=True):
                    memory[base + word] = value
            for i, address in enumerate(starts):
                start = base + address
                if not layout.forest_p <= start <= len(memory) - PACKET_WIDTH:
                    raise ValueError("full VLOAD crosses the valid memory image")
                loaded = memory[start : start + PACKET_WIDTH]
                if tuple(loaded[field] for field in fields[i]) != expected[i]:
                    raise ValueError("readout disagrees with the reference payload")
                checked += 1
    return {"verified_windows": checked, "headers": [7, 8]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dtime", type=float, default=1.0)
    parser.add_argument("--root-gates", type=int, default=2)
    parser.add_argument("--mode", choices=MODES, nargs="+")
    parser.add_argument("--adjacent-roots", action="store_true")
    parser.add_argument("--check", type=Path, help="verify a stored layout witness, without invoking CP-SAT")
    args = parser.parse_args()
    if args.check:
        print(json.dumps(verify_layout(json.loads(args.check.read_text()))))
        return
    for mode in args.mode or ("fixed", "predicate", "lookup", "shifted", "shifted-two"):
        print(
            json.dumps(solve(mode, args.dtime, root_gates=args.root_gates, adjacent_roots=args.adjacent_roots)),
            flush=True,
        )


if __name__ == "__main__":
    main()
