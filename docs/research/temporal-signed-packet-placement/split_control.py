"""Exercise native signed record continuation across the Tree and Index origins."""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import random


from kernel_build_args import args_to_build_kwargs
import problem
from scheduler_rs import build_tick_tock_kernel_ssa
from upstream.tests import frozen_problem
from verification.kernel_dataflow import check

HEIGHT = 8
BATCH = 256
ROUNDS = 7
OVERWRITE = "frame-preserving,tree=may-overwrite"


def signed_recipe():
    parent = {"depth": 3, "offset": 0, "fields": [0, 1, 2]}
    child = {"depth": 5, "offset": 24, "fields": [0, 1, 2], "stride": 7}
    signed = {"pitch": 200, "strides": [23, 15]}
    return {
        "packed": [parent, child],
        "signed": [
            parent | {"offset": 128, "signed_product": signed},
            child
            | {
                "offset": 0,
                "bilinear": {
                    "source_offset": 128,
                    "source_stride": 3,
                    "source_signed_product": signed,
                    "strides": [41, -39],
                },
            },
        ],
    }


def options(records, contract, rounds):
    return dict(
        forest_height=HEIGHT,
        batch_size=BATCH,
        rounds=rounds,
        execution_contract="graded",
        memory_contract=contract,
        index_form="mirrored",
        values_only=True,
        merge_hash_stages=True,
        cached_select="bits-flow",
        greedy_priority="wavefront",
        greedy_barriers="none",
        greedy_groups_in_flight=8,
        use_greedy=True,
        use_git_sha=False,
        select_bit_source="path",
        packet_records=records,
    )


def packet_slots(schedule, batch):
    """Bind physical slots to their emitted group and lane."""
    native = {row["id"]: row for row in schedule["ops"]}
    visits = {}
    lanes = Counter()
    for row in schedule["ssa_ops"]:
        site = row.get("source_info") or {}
        rnd = site.get("round")
        if row["opcode"] != "vload" or rnd not in (3, 5) or site.get("phase") != "tree_access":
            continue
        group = site["group"]
        slot = native[row["id"]]
        lane = lanes[group, rnd]
        lanes[group, rnd] += 1
        identity = (slot["cycle"], *(int(word) for word in slot["slot"][1:]))
        assert identity not in visits
        visits[identity] = (rnd, group * 8 + lane)
    assert len(lanes) == 2 * (batch // 8) and set(lanes.values()) == {8}
    return visits


def reference_addresses(isa, initial, tree_words, tree_base, index_base, recipe):
    parent, child = recipe
    signed = parent["signed_product"]
    steps = child["bilinear"]["strides"]
    expected = {}
    for item, value in enumerate(initial):
        node = 0
        for rnd in range(6):
            if rnd == 3:
                rank = 3 - ((node - 7) & 3)
                region = tree_base + signed["tree_offset"] if node < 11 else index_base
                address = region + parent["offset"] + signed["strides"][rank >> 1] * ((rank & 1) - 2)
                expected[rnd, item] = address
            if rnd == 5:
                branch = ((node - 1) // 2) & 1
                expected[rnd, item] = expected[3, item] + steps[branch] * ((node & 1) - 2)
            value = isa.myhash(value ^ tree_words[node])
            node = 2 * node + 1 + (value & 1)
    return expected


def tree_store_words(recipe):
    parent, child = recipe
    placement = parent["signed_product"]
    tile = placement["tree_offset"]
    blocks = set()
    for row in range(4):
        rank = 3 - row
        start = parent["offset"] + placement["strides"][rank >> 1] * ((rank & 1) - 2)
        blocks.update((start + i) // 8 * 8 for i in range(parent.get("stride", 3)))
        for step in child["bilinear"]["strides"]:
            for factor in (-2, -1):
                end = start + step * factor
                blocks.update((end + i) // 8 * 8 for i in range(child.get("stride", 3)))
    return {tile + block + lane for block in blocks for lane in range(8)}


def replay(tape, recipe, schedule, *, height=HEIGHT, batch=BATCH, rounds=ROUNDS):
    split = "signed_product" in recipe[0]
    slots = packet_slots(schedule, batch) if split else {}

    results = []
    for isa in (frozen_problem, problem):
        for seed in (123, 9241):
            rng = random.Random(seed)
            nodes = (1 << (height + 1)) - 1
            tree = isa.Tree(height, [rng.getrandbits(32) for _ in range(nodes)])
            data = isa.Input([0] * batch, [rng.getrandbits(32) for _ in range(batch)], rounds)
            entry = isa.build_mem_image(tree, data)
            expected = list(isa.reference_kernel2(entry.copy(), {}))[-1]
            tree_base, index, output = entry[4:7]

            class Trace(isa.Machine):
                def load(self, core, *slot):
                    if slot[0] != "const":
                        key = (self.cycle, *slot[1:])
                        if slot[0] == "vload" and key in slots:
                            observed[slots[key]] = core.scratch[slot[2]]
                        else:
                            register = slot[2] + (slot[3] if slot[0] == "load_offset" else 0)
                            start = core.scratch[register]
                            width = 8 if slot[0] == "vload" else 1
                            for word in range(max(tree_base, start), min(index, start + width)):
                                last_raw_read[word] = self.cycle
                    return super().load(core, *slot)

                def store(self, core, *slot):
                    start = core.scratch[slot[1]]
                    width = 8 if slot[0] == "vstore" else 1
                    for word in range(start, start + width):
                        writes.setdefault(word, self.cycle)
                    return super().store(core, *slot)

            writes = {}
            last_raw_read = {}
            observed = {}
            machine = Trace(entry.copy(), tape, isa.DebugInfo({}))
            machine.enable_debug = machine.enable_pause = False
            machine.run()
            assert machine.mem[:tree_base] == entry[:tree_base]
            assert machine.mem[output : output + batch] == expected[output : output + batch]
            assert machine.mem[output + batch :] == entry[output + batch :]
            tiles = sorted(word - tree_base for word in writes if tree_base <= word < index)
            report = dict(abi=isa.__name__, seed=seed, cycles=machine.cycle, tree_words_written=len(tiles))
            if split:
                assert set(tiles) == tree_store_words(recipe)
                allowed = set(tiles)
                assert all(
                    machine.mem[word] == entry[word]
                    for word in range(tree_base, index)
                    if word - tree_base not in allowed
                )
                addresses = reference_addresses(isa, data.values, tree.values, tree_base, index, recipe)
                assert observed == addresses
                touched_inputs = [word for word in last_raw_read if tree_base <= word < index and word in writes]
                assert touched_inputs and all(last_raw_read[word] <= writes[word] for word in touched_inputs)
                report["overwritten_raw_words_checked"] = len(touched_inputs)
                for rnd in (3, 5):
                    tree_reads = sum(address < index for (r, _), address in observed.items() if r == rnd)
                    assert 0 < tree_reads < batch
                    report[f"r{rnd}_reads"] = {"tree": tree_reads, "indices": batch - tree_reads}
            else:
                assert not tiles and machine.mem[tree_base:index] == entry[tree_base:index]
            results.append(report)
    return results


def run(records, contract, rounds, schedule):
    kwargs = args_to_build_kwargs(**options(records, contract, rounds), output_json=str(schedule))
    return build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    records = signed_recipe()
    split = deepcopy(records["signed"])
    split[0]["signed_product"]["tree_offset"] = 8
    split[1]["bilinear"]["source_signed_product"]["tree_offset"] = 8

    results = {}
    for name, recipe, contract in (
        ("packed", records["packed"], "frame-preserving"),
        ("packed_tree_dead", records["packed"], OVERWRITE),
        ("split", split, OVERWRITE),
    ):
        path = args.out / f"{name}.ssa.json"
        tape, stats = run(recipe, contract, ROUNDS, path)
        assert not stats["budget_exceeded"]
        program = json.loads(path.read_bytes())
        checked = check(tape, program)
        if not checked.ok:
            raise ValueError(checked.findings[:3])
        results[name] = {
            "issues": Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots),
            "peak_scratch": stats["peak_live"],
            "digest": sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
            "replay": replay(tape, recipe, program),
        }
    assert results.pop("packed_tree_dead") == results["packed"]
    results["packed_equal_with_overwrite_permission"] = True
    for name, recipe, contract, rounds, reason in (
        ("protected_split", split, "frame-preserving", ROUNDS, "disposable Tree and Indices"),
        ("index_only", records["signed"], OVERWRITE, ROUNDS, "leave"),
        ("late_raw_observer", split, OVERWRITE, 9, "overlaps observer"),
    ):
        try:
            run(recipe, contract, rounds, args.out / f"{name}.ssa.json")
        except (RuntimeError, ValueError) as error:
            assert reason in str(error)
            results[name] = str(error)
        else:
            raise AssertionError(f"{name} unexpectedly admitted")

    def best(eligible):
        return min(
            eligible,
            key=lambda name: (max(sample["cycles"] for sample in results[name]["replay"]), name != "packed"),
        )

    results["open_greedy_portfolio"] = {
        "protected": best(["packed"]),
        "tree_may_overwrite": best(["packed", "split"]),
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
