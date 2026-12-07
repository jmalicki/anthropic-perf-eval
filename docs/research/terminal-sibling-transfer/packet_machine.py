"""Exercise all terminal record roles and an in-place permutation and inverse on both machines."""

from collections import Counter
import json

import problem
from upstream.tests import frozen_problem
from terminal_transfer import permutation


def inverse(xs):
    result = [0] * len(xs)
    for i, x in enumerate(xs):
        result[x] = i
    return result


def cycles(mapping):
    seen = set()
    for start in range(len(mapping)):
        if start in seen:
            continue
        group = []
        i = start
        while i not in seen:
            group.append(i)
            seen.add(i)
            i = mapping[i]
        if i != start:
            raise ValueError("not a permutation")
        if len(group) > 1:
            yield group


def move_pairs(mapping):
    body = [{"load": [["const", 0, 4]]}, {"load": [["load", 0, 0]]}]
    for group in cycles(mapping):
        a, b = 8, 16
        body.extend([{"flow": [["add_imm", 1, 0, 511 + 2 * group[0]]]}, {"load": [["vload", a, 1]]}])
        for j, dest in enumerate(group[1:] + group[:1]):
            body.extend([{"flow": [["add_imm", 1, 0, 511 + 2 * dest]]}, {"flow": [["add_imm", 2, 0, 512 + 2 * dest]]}])
            row = {"store": [["store", 1, a], ["store", 2, a + 1]]}
            if j + 1 < len(group):
                row["load"] = [["vload", b, 1]]
            body.append(row)
            a, b = b, a
    return body


def run(m, mem, ops):
    machine = m.Machine(mem, ops, m.DebugInfo({}), n_cores=1)
    machine.enable_pause = False
    machine.run()
    return machine


def check_packets(m, staged, original):
    h = original[4]
    slab = original[5]
    for block in range(0, 256, 8):
        ops = []
        for lane in range(8):
            pair = block + lane
            g = pair // 2
            ops.append({"load": [["const", 32 + lane, slab + 4 * g - 4], ["const", 40 + lane, pair % 2]]})
        for at, scalar in ((4, 3), (5, h + 523 - 3 * slab), (6, h + 529 - 3 * slab)):
            ops.extend([{"load": [["const", at, scalar & 0xFFFFFFFF]]}, {"valu": [["vbroadcast", 8 * (at + 2), at]]}])
        ops.extend([{"flow": [["vselect", 80, 40, 64, 56]]}, {"valu": [["multiply_add", 88, 32, 48, 80]]}])
        for lane in range(0, 8, 2):
            ops.append({"load": [["vload", 104 + 8 * (lane + k), 88 + lane + k] for k in (0, 1)]})
        regs = run(m, staged, ops).cores[0].scratch
        for lane in range(8):
            p = block + lane
            if regs[88 + lane] != h + 511 + 6 * p:
                raise ValueError("staged affine pointer")
            for a in (0, 1):
                for b in (0, 1):
                    row = 2 * p + a
                    base = 104 + 8 * lane
                    if (
                        regs[base + 4 + a] != original[h + 511 + row]
                        or regs[base + 2 * a + b] != original[h + 1023 + 2 * row + b]
                    ):
                        raise ValueError("incorrect parent or leaf")
    return 1024


def main():
    p = permutation()
    setup = move_pairs(inverse(p))
    restore = move_pairs(p)
    tally = lambda xs: dict(Counter(e for row in xs for e, slots in row.items() for _ in slots))
    result = []
    for model in (problem, frozen_problem):
        original = model.build_mem_image(
            model.Tree(10, list(range(10000, 12047))), model.Input([0] * 256, list(range(256)), 16)
        )
        h = original[4]
        staged = run(model, original, setup).mem
        expected = original.copy()
        for pair, old in enumerate(p):
            at = h + 511 + 2 * pair
            src = h + 511 + 2 * old
            expected[at : at + 2] = original[src : src + 2]
        if staged != expected or run(model, staged, restore).mem != original:
            raise ValueError("stage or restore frame")
        result.append([model.__name__, h, check_packets(model, staged, original)])
    print(
        json.dumps(
            {
                "setup": tally(setup),
                "restore": tally(restore),
                "setup_bundles": len(setup),
                "restore_bundles": len(restore),
                "checked_paths": result,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
