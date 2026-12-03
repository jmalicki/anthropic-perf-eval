"""Check a compact D3/D5/D7 tile while keeping native direct child readout ports."""

import argparse
from itertools import product
import json
from pathlib import Path

TILE_WORDS = 64
PACKET_WIDTH = 8
ROOT_VIEWS = (-6, -5, -4)
ALL_ROWS = (1 << 16) - 1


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
    from scripts.research.core_guided_retiming import ExtendedHeader
    from verification.memory_alias import MemLayout

    if report.get("status") not in {"OPTIMAL", "FEASIBLE"}:
        raise ValueError("expected a complete layout witness")
    words = report["payload_words"]
    if len(words) != 63 or len(set(words)) != len(words) or not all(0 <= w < TILE_WORDS for w in words):
        raise ValueError("layout aliases distinct tree payloads")
    d3 = report["d3_origin"]
    steps = report["signed_steps"]
    d7 = report["d7_origin"]
    roots = report["root_ports"]
    mask = int(report["selector"], 16)
    odd = report["d7_odd_shift"]
    high = report.get("d7_high_shift", 0)

    starts = [d3, *(d3 + steps[h] * (l - 2) for h, l in product(range(2), repeat=2))]
    starts.extend(4 * q + d7 + (q & 1) * odd + ((q >> 1) & 1) * high for q in range(16))
    fields = [tuple(w - start for w in words[3 * i : 3 * i + 3]) for i, start in enumerate(starts)]
    if not all(
        all(0 <= offset < PACKET_WIDTH for offset in field) and field[1:] in ((0, 1), (6, 7)) for field in fields
    ):
        raise ValueError("payload violates the native demanded child port")
    if any(root != roots[(mask >> q) & 1] for q, (root, _, _) in enumerate(fields[-16:])):
        raise ValueError("D7 selector or root port disagrees with the actual payload")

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
    parser.add_argument("--mode", choices=("fixed", "predicate", "lookup", "shifted", "shifted-two"), nargs="+")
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
