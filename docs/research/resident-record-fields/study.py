"""Lower a packet setup with raw fields that can stay at their original addresses."""

import argparse
from collections import Counter
import json
from pathlib import Path
import random

from ortools.graph.python.linear_sum_assignment import SimpleLinearSumAssignment

import problem
from upstream.tests import frozen_problem

W = problem.VLEN
PAYLOAD_XOR = 0xB55A4F09


def resident_layout(rows, homes, tags):
    """Assign rows to physical homes, maximizing identical, unmodified fields."""
    assignment = SimpleLinearSumAssignment()
    weights = []
    for i, row in enumerate(rows):
        scores = []
        for j, home in enumerate(homes):
            score = sum(a == b and not tag for a, b, tag in zip(row, home, tags, strict=True))
            scores.append(score)
            assignment.add_arc_with_cost(i, j, -score)
        weights.append(scores)
    if assignment.solve() != assignment.OPTIMAL:
        raise ValueError("record assignment is infeasible")
    selected = {i: assignment.right_mate(i) for i in range(len(rows)) if weights[i][assignment.right_mate(i)]}
    free = iter(sorted(set(range(len(rows))) - set(selected.values())))
    order = [selected[i] if i in selected else next(free) for i in range(len(rows))]
    if sum(max(row) for row in weights) != -assignment.optimal_cost():
        raise ValueError("fixture needs a stronger independent assignment certificate")
    if sum(weights[i][j] for i, j in enumerate(order)) != -assignment.optimal_cost():
        raise ValueError("unassigned row changed the optimum")
    return order


def load_cover(sources):
    """Each marked word requires a separate width-W load, and our intervals attain that bound."""
    marks = []
    for word in sorted(set(sources)):
        if not marks or word >= marks[-1] + W:
            marks.append(word)
    return marks


def pairs(slots, engine):
    return [{engine: slots[i : i + 2]} for i in range(0, len(slots), 2)]


def lower(rows, homes, order, tags):
    moves = [
        (a, b, tag)
        for row, j in zip(rows, order, strict=True)
        for a, b, tag in zip(row, homes[j], tags, strict=True)
        if a != b or tag
    ]
    sources = [a for a, _, _ in moves]
    windows = load_cover(sources)
    lo = min(min(row) for row in rows)
    hi = max(max(home) for home in homes)
    addresses = 24
    snapshot = addresses + W * ((hi - lo + W) // W)
    temp = snapshot + W * len(windows)
    if temp > problem.SCRATCH_SIZE:
        raise ValueError("snapshot and address vectors exceed physical scratch")
    # s0 is zero at entry. All offsets are relative to the runtime tree pointer.
    tape = [{"load": [("const", 1, 4), ("const", 2, W)]}, {"load": [("load", 3, 1)], "valu": [("vbroadcast", 8, 2)]}]
    for lane in range(W):
        tape.append({"flow": [("add_imm", addresses + lane, 3, lo + lane)]})
    for offset in range(W, hi - lo + 1, W):
        tape.append({"valu": [("+", addresses + offset, addresses + offset - W, 8)]})

    def addr(word):
        return addresses + word - lo

    tape += pairs([("vload", snapshot + W * i, addr(first)) for i, first in enumerate(windows)], "load")
    source_regs = {s: snapshot + W * i + s - first for i, first in enumerate(windows) for s in range(first, first + W)}
    masks = set(tags) - {0}
    encoded_regs = {}
    xors = []
    if masks:
        (mask,) = masks
        tape.extend([{"load": [("const", 4, mask)]}, {"valu": [("vbroadcast", 16, 4)]}])
        tagged = {source_regs[source] for source, _, tag in moves if tag}
        plain = {source_regs[source] for source, _, tag in moves if not tag}
        for i in range(len(windows)):
            base = snapshot + W * i
            lanes = set(range(base, base + W))
            if not tagged & lanes:
                continue
            dest = base
            if plain & lanes:
                dest = temp
                temp += W
            xors.append(("^", dest, base, 16))
            encoded_regs.update({reg: dest + reg - base for reg in tagged & lanes})
        if temp > problem.SCRATCH_SIZE:
            raise ValueError("tagged source copies exceed physical scratch")
        cap = problem.SLOT_LIMITS["valu"]
        tape.extend({"valu": xors[i : i + cap]} for i in range(0, len(xors), cap))
    destinations = []
    for source, dest, tag in moves:
        reg = source_regs[source]
        destinations.append(("store", addr(dest), encoded_regs[reg] if tag else reg))
    tape.extend(pairs(destinations, "store"))
    return tape, {
        "resident_words": sum(map(len, rows)) - len(moves),
        "moved_words": len(moves),
        "setup_tag_valu": len(xors),
        "source_vloads": len(windows),
        "load_witness": windows,
        "setup_scratch_extent": temp,
        "setup_issues": dict(sum((Counter({e: len(v) for e, v in b.items()}) for b in tape), Counter())),
        "setup_cycles": len(tape),
    }


def check(rows, homes, order, tags, tape):
    # One replay uses distinct word IDs, the other uses full-width input data.
    for model in (frozen_problem, problem):
        for seed in (123, 9241):
            random.seed(seed)
            forest = model.Tree.generate(10)
            inp = model.Input.generate(forest, 256, 16)
            mem = model.build_mem_image(forest, inp)
            base = mem[4]
            if seed == 123:
                tree_words = range(1, len(forest.values) + 1)
            else:
                tree_words = [random.getrandbits(32) for _ in forest.values]
            mem[base : base + len(forest.values)] = tree_words
            expected = mem.copy()
            for row, j in zip(rows, order, strict=True):
                for src, dest, tag in zip(row, homes[j], tags, strict=True):
                    expected[base + dest] = mem[base + src] ^ tag
            # Read each consumer's complete physical window from the resulting
            # image, including the valid overread beyond the final payload.
            queries = [{"flow": [("add_imm", 5, 3, homes[j][0])]} for j in order]
            m = model.Machine(mem, tape, model.DebugInfo(scratch_map={}), n_cores=1)
            m.run()
            if m.mem != expected:
                raise ValueError("setup changed a required version or the surrounding frame")
            for query, row in zip(queries, rows, strict=True):
                m.program = [query, {"load": [("vload", 8, 5)]}]
                m.cores[0].pc = 0
                m.cores[0].state = model.CoreState.RUNNING
                m.run()
                if m.cores[0].scratch[8 : 8 + len(tags)] != [mem[base + s] ^ t for s, t in zip(row, tags, strict=True)]:
                    raise ValueError("wrong packet readout")


def rotate_rank_layout(n, rows, homes, child_ports):
    """Invert an odd affine rank after rotating a single index bit."""
    if n < 2 or n & (n - 1):
        raise ValueError("rotating a rank bit requires a power-of-two extent")

    # Pin the shared bias by a compile-time layout comparison. Matching all
    # pairs avoids fitting a particular traced sequence of traversal ranks.
    def permutation(bias):
        order = [None] * n
        for j in range(n):
            r = (3 * ((j >> 1) + (n >> 1) * (j & 1)) + bias) % n
            order[r] = j
        return order

    def retained_children(bias):
        return sum(all(rows[r][p] == homes[j][p] for p in child_ports) for r, j in enumerate(permutation(bias)))

    bias = max(range(n), key=retained_children)
    order = permutation(bias)
    correction = 6 * n - 6
    # For a physical record offset x=3*j, reconstruct the ordinary depth-two
    # descendant offset using AND, adds, and multiplies, with no lookup table.
    for r, j in enumerate(order):
        x = 3 * j
        rank_times_four = (2 * x + 4 * bias + correction * (x & 1)) & (4 * n - 4)
        for path in range(4):
            if rank_times_four + path != 4 * r + path:
                raise ValueError("permutation or descendant address mismatch")
    return order, {"bias": bias, "odd_correction": correction % (4 * n), "mask": 4 * n - 4}


def check_rotated_exit(n, order, rule):
    """Replay the five vector operations converting a relative record offset to 4*rank."""
    for model in (frozen_problem, problem):
        for start in range(0, n, W):
            ranks = range(start, start + W)
            ops = [
                {"valu": [("&", 48, 0, 8), ("+", 56, 0, 0)]},
                {"valu": [("multiply_add", 64, 48, 16, 56)]},
                {"valu": [("+", 72, 64, 24)]},
                {"valu": [("&", 80, 72, 32)]},
            ]
            m = model.Machine([0] * W, ops, model.DebugInfo(scratch_map={}), n_cores=1)
            scratch = m.cores[0].scratch
            scratch[:W] = [3 * order[r] for r in ranks]
            for bank, value in ((8, 1), (16, rule["odd_correction"]), (24, 4 * rule["bias"]), (32, rule["mask"])):
                scratch[bank : bank + W] = [value] * W
            m.run()
            if scratch[80 : 80 + W] != [4 * r for r in ranks]:
                raise ValueError("machine readout disagrees with the heap rank")


def affine_exit(order):
    ranks = sorted(range(len(order)), key=order.__getitem__)
    step = [4 * (b - a) for a, b in zip(ranks, ranks[1:])]
    return len(set(step)) == 1


def study(n, root_first):
    rows = [(n - 1 + i, 2 * n - 1 + 2 * i, 2 * n + 2 * i) for i in range(n)]
    homes = [tuple(n - 1 + 3 * i + k for k in range(3)) for i in range(n)]
    root_port = 0 if root_first else 2
    if not root_first:
        rows = [(left, right, root) for root, left, right in rows]
    child_ports = [p for p in range(3) if p != root_port]
    rotated, rule = rotate_rank_layout(n, rows, homes, child_ports)
    check_rotated_exit(n, rotated, rule)
    out = {}
    for domain, tags in (
        ("raw", (0, 0, 0)),
        ("xor", (PAYLOAD_XOR,) * 3),
        ("raw_children", tuple(PAYLOAD_XOR if k == root_port else 0 for k in range(3))),
    ):
        # All legal assignments have to acquire these original words even if
        # row collisions are ignored completely. The widely spaced marks give
        # an independent lower bound that does not depend on the chosen layout.
        compulsory = {s for row in rows for p, s in enumerate(row) if tags[p] or all(home[p] != s for home in homes)}
        minimum_reads = len(load_cover(compulsory))
        for variant, order in (
            ("ordinal", list(range(n))),
            ("reversed", list(reversed(range(n)))),
            ("resident", resident_layout(rows, homes, tags)),
            ("rotated", rotated),
        ):
            tape, receipt = lower(rows, homes, order, tags)
            check(rows, homes, order, tags, tape)
            out[f"{domain}_{variant}"] = receipt | {
                "order": order,
                "affine_d9_exit": affine_exit(order),
                "all_orders_source_vload_floor": minimum_reads,
            }
            if variant == "rotated":
                out[f"{domain}_{variant}"]["exit"] = rule
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    records = {
        f"{n}_{ports}": study(n, ports == "root_first") for n in (8, 128) for ports in ("root_first", "children_first")
    }
    args.out.write_text(
        "{\n" + ",\n".join(f'  "{k}": ' + json.dumps(v, separators=(",", ":")) for k, v in records.items()) + "\n}\n"
    )
