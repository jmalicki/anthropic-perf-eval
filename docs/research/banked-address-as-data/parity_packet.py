"""Count R6 child XORs with the same source as their arm selector."""

import collections
import json
import sys


def inspect(d):
    groups = {int(g): vs for g, vs in d["vector_group_lanes"].items()}
    definitions = {o.get("dest"): o for o in d["ssa_ops"]}

    def producer(v):
        return definitions.get(f"v{v}_v") or definitions[f"v{v}_s"]

    def args(o):
        return [v["VReg"]["id"] for v in o["srcs"]]

    count = collections.Counter()
    for op in d["ssa_ops"]:
        if op.get("region", {}).get("round") != 6 or op["opcode"] != "select_choice":
            continue
        pred, yes, no = args(op)
        mask = producer(pred)
        assert mask["opcode"] == "&"
        h, one = args(mask)
        assert producer(one)["opcode"] == "==" and args(producer(one)) == [0, 0]
        bases = [[], []]
        for lane, (left, right) in enumerate(zip(groups[yes], groups[no], strict=True)):
            x, y = producer(left), producer(right)
            assert x["opcode"] == y["opcode"] == "^"
            hv0, n0 = args(x)
            hv1, n1 = args(y)
            assert hv0 == hv1 == groups[h][lane]
            assert any(vs[:2] == [n0, n1] or vs[:2] == [n1, n0] for vs in groups.values())
            for offsets, field in zip(bases, (n0, n1), strict=True):
                a = d["vreg_to_addr"][f"VReg {{ id: {field}, width: Scalar }}"]
                offsets.append(a - lane)
            count["lanes"] += 1
        count["already_contiguous_vector_arms"] += sum(len(set(offsets)) == 1 for offsets in bases)
        count["minimum_words_to_repack_both_existing_arms"] += sum(
            8 - max(collections.Counter(offsets).values()) for offsets in bases
        )
        count["groups"] += 1
    return dict(count)


def check(k):
    m = 1 << k
    admit = 0
    for lo in range(m):
        for hi in range(m):

            def f(x):
                return x ^ (hi if x & 1 else lo)

            a = (f(1) - f(0)) % m
            admissible = all((a * x + f(0)) % m == f(x) for x in range(m))
            # Even/odd subsequences must have common slope. XOR with
            # a constant is affine on the shorter word iff its low k-2
            # bits are all equal; the high bit is free.
            low_mask = (1 << (k - 2)) - 1
            c = (lo >> 1) & low_mask
            expected = (
                c in (0, low_mask) and ((hi >> 1) & low_mask) == c and a % (m // 2) == (1 if c == 0 else -1) % (m // 2)
            )
            assert admissible == expected
            admit += admissible
    return admit


if __name__ == "__main__":
    print(inspect(json.load(open(sys.argv[1]))))
    print({k: check(k) for k in range(3, 9)})
