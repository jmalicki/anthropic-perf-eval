"""Check one public-861 instance of resident constant-predicate reuse."""

import argparse
import json
import random
from collections import Counter
from pathlib import Path

from scripts.public_kernel_archive import write_new_or_equal
from scripts.public_reference_census import CensusMachine
from scripts.research.dispatch_cone_audit import graph
from scripts.research.extend_public_dispatch import prefix_values
from scripts.research.public_861_endpoint_bound import (
    CERTIFICATE,
    certified_layers,
    scratch_access,
    summarize_schedule,
)
from solver.finite_jump_domains import analyse, frozen_header
from upstream.tests import frozen_problem as frozen

CONSUMER = 13
REMOVED = set(range(1507, 1511))


def truth_mask(values):
    mask = []
    for value in values:
        if not value or (0 in value and len(value) != 1):
            return None
        mask.append(0 not in value)
    return tuple(mask)


def reuse(kernel, certificate, *, substitute=750):
    code = kernel["instrs"]
    layers = certified_layers(kernel, certificate)
    (old,) = code[CONSUMER]["flow"]
    op, dest, predicate, yes, no = old
    if op != "vselect":
        raise ValueError("expected a vector predicate")
    if not 0 <= substitute <= frozen.SCRATCH_SIZE - frozen.VLEN:
        raise ValueError("resident predicate is outside scratch")
    _, known, _, _ = prefix_values(kernel, CONSUMER - 1, predicate)
    old_mask = truth_mask(known[predicate : predicate + frozen.VLEN])
    new_mask = truth_mask(known[substitute : substitute + frozen.VLEN])
    if old_mask is None or old_mask != new_mask:
        raise ValueError("resident predicate does not have the same proved truth mask")
    new = [op, dest, substitute, yes, no]
    reads, _ = scratch_access("flow", tuple(new))
    if REMOVED.intersection(reads):
        raise ValueError("new select still reads a retired word")

    uses, _ = graph(code, layers)
    kept = []
    retired = set()
    for index, slot in enumerate(code[0]["alu"]):
        opcode, word, lhs, rhs = slot
        if word not in REMOVED:
            kept.append(slot)
            continue
        if opcode != "==" or lhs != rhs or uses[(0, "alu", index)] != {(CONSUMER, "flow", 0)}:
            raise ValueError("startup comparison does not have the expected sole consumer")
        retired.add(word)
    if retired != REMOVED:
        raise ValueError("expected four startup comparisons")

    # The complete scratch state reconverges in the common prefix as soon as
    # the original single-consumer definitions have all been overwritten.
    unwritten = retired.copy()
    for pc in range(CONSUMER + 1, certificate["indirect"][0]["step"]):
        for engine, slots in code[pc].items():
            for slot in slots:
                _, writes = scratch_access(engine, tuple(slot))
                unwritten.difference_update(writes)
        if not unwritten:
            break
    if unwritten:
        raise ValueError("retired scratch words do not reconverge before dispatch")

    patched = code.copy()
    patched[0] = {**code[0], "alu": kept}
    patched[CONSUMER] = {**code[CONSUMER], "flow": [new]}
    return {**kernel, "instrs": patched}, old_mask, pc


def replay(original, candidate, seed_count):
    baseline_count = Counter()
    candidate_count = Counter()
    for seed in range(seed_count):
        random.seed(seed)
        tree = frozen.Tree.generate(original["forest_height"])
        inp = frozen.Input.generate(tree, original["batch_size"], original["rounds"])
        memory = frozen.build_mem_image(tree, inp)
        runs = []
        for data in (original, candidate):
            machine = CensusMachine(memory, data["instrs"], frozen.DebugInfo(scratch_map={}))
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            runs.append(machine)
        before, after = runs
        expected = list(frozen.reference_kernel2(memory.copy()))[-1]
        begin = memory[6]
        end = begin + original["batch_size"]
        if (
            before.pcs != after.pcs
            or before.mem != after.mem
            or before.cores[0].scratch != after.cores[0].scratch
            or after.mem[begin:end] != expected[begin:end]
            or (before.cycle, after.cycle) != (861, 861)
        ):
            raise ValueError(f"frozen behavior differs at seed {seed}")
        before_slots = Counter()
        after_slots = Counter()
        for machine, census in ((before, before_slots), (after, after_slots)):
            for (engine, _), count in machine.slots.items():
                census[engine] += count
        if before_slots - after_slots != {"alu": 4} or after_slots - before_slots:
            raise ValueError(f"unexpected slot difference at seed {seed}")
        baseline_count, candidate_count = before_slots, after_slots
    return {
        "seeds": seed_count,
        "original_slots": dict(baseline_count),
        "candidate_slots": dict(candidate_count),
        "cycles": [861, 861],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--certificate", type=Path, default=CERTIFICATE)
    parser.add_argument("--seeds", type=int, default=16)
    args = parser.parse_args()
    if args.seeds < 1:
        parser.error("--seeds must be positive")
    data = json.loads(args.kernel.read_text())
    certificate = json.loads(args.certificate.read_text())
    candidate, mask, reconvergence = reuse(data, certificate)
    domains = analyse(candidate["instrs"], header=frozen_header(candidate))
    if (
        domains["status"] != "PROVED"
        or domains["indirect"] != certificate["indirect"]
        or [domains["lower_cycles"], domains["upper_cycles"]] != [861, 861]
    ):
        raise ValueError("candidate did not preserve the certified jump domains and count")
    report = replay(data, candidate, args.seeds)
    bound = summarize_schedule(candidate["instrs"], certified_layers(data, certificate))
    write_new_or_equal(args.out, json.dumps(candidate, separators=(",", ":")).encode())
    print(
        json.dumps(
            {
                "truth_mask": list(map(int, mask)),
                "state_reconverges_after_pc": reconvergence,
                **report,
                "work_lanes": bound["work_lanes"],
                "forced_idle": bound["forced_idle_with_fixed_scratch_binding"],
                "lane_deficit_at_860": bound["lane_deficit_at_860"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
