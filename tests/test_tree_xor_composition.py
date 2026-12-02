"""Check composed packet access and raw-root XOR against both machine layouts."""

from collections import Counter
import json
import os
import random

import pytest

import problem as dev
from kernel_build_args import build_kernel_with_args
from upstream.tests import frozen_problem as frozen


def covering_input(tree, batch, rounds, visits, rng):
    """Include the leftmost and rightmost parent of each visit in SIMD group zero."""
    targets = {(r, parent) for r, depth in visits for parent in (2**depth - 1, 2 ** (depth + 1) - 2)}
    values = []
    for _ in range(10000):
        initial = rng.getrandbits(32)
        value, idx = initial, 0
        reached = set()
        for r in range(rounds):
            if (r, idx) in targets:
                reached.add((r, idx))
            value = frozen.myhash(value ^ tree.values[idx])
            idx = 2 * idx + 1 + (value & 1)
            if idx >= len(tree.values):
                idx = 0
        if reached:
            values.append(initial)
            targets -= reached
        if not targets:
            break
    assert not targets and len(values) <= frozen.VLEN
    values.extend(rng.getrandbits(32) for _ in range(batch - len(values)))
    return frozen.Input([0] * batch, values, rounds)


@pytest.mark.parametrize(
    ("shallow", "deep", "batch", "prefix", "index_form", "values_only"),
    [
        ([1, 3], 0, 32, 2, "mirrored", False),
        ([2, 1], 1, 136, 1, "zero-based", True),
        ([0, 2], 0, 32, 4, "mirrored", True),
    ],
)
def test_composed_packet_visits_and_raw_root(shallow, deep, batch, prefix, index_form, values_only):
    height, rounds = 7, 13
    visits = [(3, 3, shallow[0]), (11, 3, shallow[1])]
    if deep:
        visits.append((5, 5, deep))
    offsets = {3: 104 if deep else 0, 5: 0}
    bundles, stats = build_kernel_with_args(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        use_greedy=True,
        shallow_packet_groups=shallow,
        packet_groups=deep,
        raw_root_groups=prefix,
        index_form=index_form,
        values_only=values_only,
        merge_hash_stages=True,
        output_json=os.devnull,
        use_git_sha=False,
        verbose=False,
    )
    assert not stats["budget_exceeded"]
    program = json.loads(json.dumps(list(bundles)))
    stores = [op[0] for bundle in program for op in bundle.get("store", [])]
    assert stores == ["vstore"] * (3 + 12 * bool(deep) + (2 - values_only) * batch // frozen.VLEN)
    for seed in (371, 1743):
        rng = random.Random(seed)
        tree = frozen.Tree(height, [rng.getrandbits(32) for _ in range(2 ** (height + 1) - 1)])
        inp = covering_input(tree, batch, rounds, [(r, d) for r, d, n in visits if n], rng)
        for isa in (frozen, dev):
            mem = isa.build_mem_image(tree, inp)
            trace = {}
            expected = list(isa.reference_kernel2(mem.copy(), trace))[-1]
            idx_base = mem[5]
            expected_reads = Counter(
                idx_base + offsets[d] + 3 * (trace[r, lane, "idx"] - (2**d - 1))
                for r, d, n in visits
                for lane in range(n * isa.VLEN)
            )
            # The input-index vloads can use the same addresses before packing.
            # Identify actual packet reads by the pre-XORed triple in memory.
            triples = {}
            for d in {d for _, d, n in visits if n}:
                first = 2**d - 1
                for parent in range(first, 2 * first + 1):
                    base = idx_base + offsets[d] + 3 * (parent - first)
                    words = [tree.values[i] ^ 0xB55A4F09 for i in (parent, 2 * parent + 1, 2 * parent + 2)]
                    triples[base] = words
                    if values_only:
                        expected[base : base + 3] = words
                # The extreme unaligned vload consumes the five words past the table.
                assert expected_reads[idx_base + offsets[d] + 3 * first] > 0
            if values_only:
                changed = {a + i for a in triples for i in range(3)}
                for a in range(idx_base, mem[6]):
                    if a not in changed:
                        expected[a] = mem[a]

            actual_reads = Counter()

            class CountReads(isa.Machine):
                def load(self, core, *slot):
                    if slot[0] == "vload":
                        addr = core.scratch[slot[2]]
                        if addr in triples and self.mem[addr : addr + 3] == triples[addr]:
                            actual_reads[addr] += 1
                    super().load(core, *slot)

            machine = CountReads(mem, program, isa.DebugInfo({}))
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            assert machine.mem == expected
            assert actual_reads == expected_reads


def test_packet_and_raw_prefixes_round_trip_and_override_independently(tmp_path):
    from kernel_build_args import emission_options

    choices = {"packet_groups": 3, "shallow_packet_groups": [5, 1], "raw_root_groups": 7}
    plan = tmp_path / "plan.json"
    access = ["bits" if r % 11 <= 3 else "gather" for r in range(16)]
    plan.write_text(json.dumps({"access": access, **choices}))
    for overrides in ({}, {"packet_groups": 0}, {"raw_root_groups": 0}, {"shallow_packet_groups": [0, 0]}):
        options = emission_options({"emission_plan": str(plan), **overrides}.get)
        assert {key: options[key] for key in choices} == choices | overrides
