"""Look for paid R7 address operands already supplied by the dual16 program."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random
import sys

import numpy as np

import problem
from upstream.tests import frozen_problem

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / study) for study in ("r7-setup-closure", "r7-upstream-successor")]
from audit import C5, inverse_hash, reference_walk  # noqa: E402
from study_setup import DUAL16_SHA, Scratch, r7_cover, read_tape  # noqa: E402

MODULUS = 1 << 32
MASK = MODULUS - 1
SEEDS = (123, 9241, *range(1, 47))


def run(machine_module, code, versions, seed, target=None):
    random.seed(seed)
    tree = machine_module.Tree.generate(10)
    inputs = machine_module.Input.generate(tree, 256, 16)
    if target is not None:
        value = 8
        nodes, hashes = reference_walk(tree, value, 6)
        child = 2 * nodes[-1] + 1 + (hashes[-1] & 1)
        raw = hashes[-1] ^ inverse_hash(target ^ C5)
        assert 0 <= raw < 1 << 30
        tree.values[child] = raw
        assert machine_module.myhash(hashes[-1] ^ raw) ^ C5 == target
        inputs = machine_module.Input([0] * 256, [value] * 256, 16)
    initial = machine_module.build_mem_image(tree, inputs)
    image = machine_module.Input(inputs.indices.copy(), inputs.values.copy(), inputs.rounds)
    machine_module.reference_kernel(tree, image)

    class Recorder(machine_module.Machine):
        def step(self, instr, core):
            tick = self.cycle
            super().step(instr, core)
            idx, words = versions[tick]
            self.trace_words[idx] = [core.scratch[word] for word in words]

    machine = Recorder(initial, code, machine_module.DebugInfo({}))
    machine.enable_pause = False
    machine.trace_words = np.zeros(sum(len(row[1]) for row in versions.values()) + 1, dtype=np.uint64)
    machine.run()
    cut = initial[5]
    values = initial[6]
    assert machine.cycle == len(code)
    assert machine.mem[:cut] == initial[:cut]
    assert machine.mem[values : values + 256] == image.values
    return machine.trace_words


def affine_hits(values, goal, candidates):
    """Find affine encodings modulo one machine word, including nonunit scales."""
    goal = goal.astype(np.uint64)
    y = (goal - goal[0]) & MASK
    max_twos = min((int(delta) & -int(delta)).bit_length() - 1 for delta in y if delta)
    x = (values[:, candidates] - values[0, candidates]) & MASK
    # Scale cannot remove powers of two from a source difference. For each
    # candidate divide both differences by their common power of two and use
    # an odd reduced source difference to invert the multiplier.
    remaining = np.ones(len(candidates), dtype=bool)
    hits = 0
    for n in range(max_twos + 1):
        at_least_one_odd = ((x >> n) & 1).astype(bool)
        selected = np.flatnonzero(remaining & np.any(at_least_one_odd, axis=0))
        remaining[selected] = False
        pivot = np.argmax(at_least_one_odd[:, selected], axis=0)
        reduced = x[:, selected] >> n
        lead = reduced[pivot, np.arange(len(selected))]
        target = y >> n
        mask = MASK >> n
        consistent = np.all(((reduced * target[pivot] - lead * target[:, None]) & mask) == 0, axis=0)
        hits += int(np.sum(consistent))
    return hits


def parity_witness(module, tape, graph, versions, offsets, lows):
    pairs = defaultdict(set)
    targets = (76, 77, 78)
    for target in targets:
        trace = run(module, tape, versions, 123, target=target)
        for lo in lows:
            _, dest, pred, _, anchor = graph.slots[lo]
            for lane in range(8):
                bit_ref = graph.source(pred + lane, lo[0])
                bit = graph.slots[bit_ref]
                assert bit[0] == "&"
                bit_lane = pred + lane - bit[1]
                operands = [operand + bit_lane for operand in bit[2:]]
                arg_refs = [graph.source(operand, bit_ref[0]) for operand in operands]
                assert sorted(
                    int(trace[offsets[ref, word]]) for ref, word in zip(arg_refs, operands, strict=True)
                ) == sorted((1, target))
                anchor_value = int(trace[offsets[graph.source(anchor + lane, lo[0]), anchor + lane]])
                pointer_value = int(trace[offsets[lo, dest + lane]])
                pairs[lo, lane].add((target, anchor_value, pointer_value))
    for values in pairs.values():
        (even, anchor, p0), (odd, h1, p1), (changed, h2, p2) = sorted(values)
        assert (even, odd, changed) == targets
        assert anchor == h1 == h2 and p0 == p2 == anchor and p1 == anchor - 4
    return {"targets": targets, "verified_low_pointer_sites": len(pairs)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input", type=Path, nargs="?", default=HERE.parent / "interleaved-pooled-retiming/dual16-887.json.gz"
    )
    args = parser.parse_args()
    tape = read_tape(args.input, DUAL16_SHA)
    graph = Scratch(tape)
    r7, _, _ = r7_cover(graph)
    lows = sorted(
        ref
        for ref in r7
        if graph.slots[ref][0] == "multiply_add" and sum(graph.slots[use][0] == "vload" for use in graph.uses[ref]) == 8
    )
    assert len(lows) == 32
    exclusive_low_bits = sum(
        graph.edges[word, graph.source(word, ref[0])] == {ref}
        for ref in lows
        for word in range(graph.slots[ref][2], graph.slots[ref][2] + 8)
    )
    assert exclusive_low_bits == 256

    offsets = {(None, 0): 0}
    clocks = [-1]
    versions = defaultdict(lambda: ([], []))
    for ref, words in graph.write.items():
        for word in words:
            idx = len(offsets)
            offsets[ref, word] = idx
            clocks.append(ref[0])
            versions[ref[0]][0].append(idx)
            versions[ref[0]][1].append(word)
    clocks = np.asarray(clocks)
    for tick, (idx, words) in tuple(versions.items()):
        versions[tick] = np.asarray(idx, dtype=np.int64), words
    # The zero-write bundle path must index with an integer vector too.
    for tick in range(len(tape)):
        if tick not in versions:
            versions[tick] = np.empty(0, dtype=np.int64), []
    counts = Counter(engine for bundle in tape for engine, ops in bundle.items() for _ in ops)
    # A positive case with a nonunit difference and a repeated-value negative.
    known = np.asarray([[4, 9], [12, 9], [20, 9], [28, 9]], dtype=np.uint64)
    goal = np.asarray([0, 4, 8, 12], dtype=np.uint64)
    assert affine_hits(known, goal, np.asarray([0, 1])) == 0
    assert affine_hits(known, goal * 2, np.asarray([0, 1])) == 1

    result = {
        "tape_digest": DUAL16_SHA,
        "seeds": SEEDS,
        "cycles": len(tape),
        "issues": dict(counts),
        "arithmetic": counts["alu"] + 8 * counts["valu"],
        "low_bit_lanes_exclusive_to_pointer": exclusive_low_bits,
        "checks": [],
    }
    for module in (frozen_problem, problem):
        values = np.stack([run(module, tape, versions, seed) for seed in SEEDS])
        issued = Counter()
        prior_versions_tested = 0
        matches = Counter()
        witnesses = defaultdict(list)
        for lo in lows:
            _, destination, low, stride, base = graph.slots[lo]
            high_ref = graph.version(lo, base)
            high = graph.slots[high_ref]
            fmt = high[0]
            issued[fmt] += 1
            candidates = np.flatnonzero(clocks < lo[0])
            prior_versions_tested += 8 * len(candidates)
            for lane in range(8):

                def at(ref, word):
                    return values[:, offsets[ref, word]]

                def arg(ref, word):
                    source = graph.source(word, ref[0])
                    return at(source, word) if source else values[:, 0]

                b5, b6 = arg(high_ref, high[2] + lane), arg(lo, low + lane)
                assert {int(x) for x in b5} == {0, 1}, (lo, high, lane, b5)
                assert {int(x) for x in b6} == {0, 1}
                digit = 2 * b5 + b6
                assert len(set(digit)) == 4
                exact = at(lo, destination + lane)
                anchor = arg(high_ref, high[4] + lane)
                assert np.all(arg(lo, stride + lane) == (MASK - 3))
                assert np.all(((anchor - 4 * digit) & MASK) == exact)
                # Retention and arbitrary scalar packing are free. Exclude the
                # original high result when asking for an independent high arm.
                old_high = offsets[high_ref, base + lane]
                high_goal = at(high_ref, base + lane)
                alternatives = {
                    "two_bit_displacement_affine": affine_hits(
                        values, (-4 * digit.astype(np.int64)) & MASK, candidates
                    ),
                    "exact_pointer": int(np.sum(np.all(values[:, candidates] == exact[:, None], axis=0))),
                    "independent_high": int(
                        np.sum(np.all(values[:, candidates] == high_goal[:, None], axis=0) & (candidates != old_high))
                    ),
                }
                for kind, count in alternatives.items():
                    matches[fmt, kind] += bool(count)
                    if count and len(witnesses[kind]) < 6:
                        witnesses[kind].append([lo[0], lo[2], lane, count, fmt])
        result["checks"].append(
            {
                "layout": module.__name__,
                "raw_hash_control": parity_witness(module, tape, graph, versions, offsets, lows),
                "group_sources": dict(issued),
                "prior_word_versions_tested_over_all_lanes": prior_versions_tested,
                "lanes_with_candidates": {f"{fmt}/{kind}": count for (fmt, kind), count in sorted(matches.items())},
                "example_candidate_counts": dict(witnesses),
            }
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
