"""Place 32 seven-word records in a certified tree lease and restore it.

Uses the original physical tape and existing masked originals as backing.
This diagnostic serializes placement/restore at two cuts; it is not a schedule
for a kernel that consumes the new records.
"""

import argparse
import json
from pathlib import Path
import random


from collections import Counter
from dataclasses import dataclass

from recoverable_windows import minimum_reads, source_report

import problem as local
from scripts.inspect_schedule import slot_effects
from upstream.tests import frozen_problem as upstream


BINARY = {"+", "-", "*", "//", "cdiv", "^", "&", "|", "<<", ">>", "%", "<", "=="}
ARITY = {
    "alu": {name: 4 for name in BINARY},
    "valu": {**dict.fromkeys(BINARY, 4), "vbroadcast": 3, "multiply_add": 5},
    "load": {"const": 3, "load": 3, "load_offset": 4, "vload": 3},
    "store": {"store": 3, "vstore": 3},
    "flow": {"add_imm": 4, "select": 5, "vselect": 5},
}
VLEN = local.VLEN
SCRATCH_SIZE = min(local.SCRATCH_SIZE, upstream.SCRATCH_SIZE)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def scratch_words(tape):
    """Reject unsupported opcodes before asking the shared range decoder."""
    used = set()
    for bundle in tape:
        require(bool(bundle) and any(bundle.values()), "Empty bundles are unsupported")
        for engine, slots in bundle.items():
            require(engine in ARITY, f"Unsupported engine: {engine}")
            require(
                len(slots) <= min(local.SLOT_LIMITS[engine], upstream.SLOT_LIMITS[engine]),
                f"Too many {engine} slots",
            )
            for slot in slots:
                require(
                    slot and ARITY[engine].get(slot[0]) == len(slot) and all(type(value) is int for value in slot[1:]),
                    f"Unsupported {engine} slot: {slot}",
                )
                for ranges in slot_effects(engine, list(slot)):
                    for address, width in ranges:
                        require(
                            0 <= address <= SCRATCH_SIZE - width,
                            f"Out-of-bounds scratch range in {engine} {slot}",
                        )
                        used.update(range(address, address + width))
    return used


@dataclass
class Probe:
    tape: list
    overwrite: list
    restore: list
    scratch: set
    read_starts: list


def replay(abi, tape, memory, boundaries):
    snapshots = {}

    class Checkpoints(abi.Machine):
        def step(self, instruction, core):
            address = core.pc - 1
            if address in boundaries:
                snapshots[address] = self.mem.copy()
            super().step(instruction, core)

    machine = Checkpoints(memory[:], tape, abi.DebugInfo({}), n_cores=1)
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    require(snapshots.keys() == set(boundaries), "A checkpoint was not reached")
    require(machine.cycle == len(tape), "Physical cycle count differs from tape length")
    return machine.mem, snapshots, machine.cycle


def costs(tape):
    slots = Counter()
    for bundle in tape:
        for engine, ops in bundle.items():
            slots[engine] += len(ops)
    return {"cycles": len(tape), "slots": dict(sorted(slots.items()))}


def target_groups(words):
    """Use full-width stores where possible and split at every address gap."""
    group = []
    for word in sorted(words):
        if group and (len(group) == VLEN or word != group[-1] + 1):
            yield group
            group = []
        group.append(word)
    if group:
        yield group


def instrument_records(tape, backing, fields, *, tree_words, slab_words, after, restore_after):
    """Insert a mapped placement and restore, both using only globally free scratch.

    fields[tree_offset] is (kind, slab_offset, xor_mask), with kind 'load' to
    copy from the slab or 'pointer' to materialize its absolute address.
    backing[tree_offset] is (slab_offset, xor_mask) for each original tree word.
    """
    require(0 <= after < restore_after < len(tape) - 1, "Invalid bundle cuts")
    require(VLEN <= slab_words, "Slab too short for a vector load")
    require(backing and set(backing) == set(fields), "Backing must cover each field exactly")
    require(all(0 <= word < tree_words for word in fields), "Tree field out of bounds")
    originals = {word: ("load", offset, mask) for word, (offset, mask) in backing.items()}
    for mapping in (fields, originals):
        require(
            all(
                0 <= offset < slab_words and 0 <= mask < 2**32 and (kind == "load" or (kind == "pointer" and mask == 0))
                for kind, offset, mask in mapping.values()
            ),
            "Invalid field kind, offset or mask",
        )

    old_scratch = scratch_words(tape)
    free = set(range(SCRATCH_SIZE)) - old_scratch

    def reserve(width):
        for address in sorted(free):
            words = set(range(address, address + width))
            if words <= free:
                free.difference_update(words)
                return address
        raise ValueError(f"Need {width} contiguous globally unused scratch words")

    result = reserve(VLEN)
    tree_base, slab_base, tree_ptr, slab_ptr = [reserve(1) for _ in range(4)]
    used_masks = sorted(
        {mask for mapping in (fields, originals) for kind, _, mask in mapping.values() if kind == "load"}
    )
    masks = {mask: reserve(1) for mask in used_masks}
    setup = [
        {"load": [("const", tree_base, 4), ("const", slab_base, 5)]},
        {"load": [("load", tree_base, tree_base), ("load", slab_base, slab_base)]},
    ]
    constants = [("const", address, mask) for mask, address in masks.items()]
    setup.extend({"load": constants[i : i + 2]} for i in range(0, len(constants), 2))

    def write(mapping):
        packets = minimum_reads(
            (offset for kind, offset, _ in mapping.values() if kind == "load"),
            VLEN,
            slab_words,
        )
        cover = {offset: start for start in packets for offset in range(start, start + VLEN)}
        references = Counter(cover[offset] for kind, offset, _ in mapping.values() if kind == "load")
        live = {}
        bundles = []
        for words in target_groups(mapping):
            requested = [mapping[word] for word in words]
            # Keep a backing packet only through the stores that need its words.
            for start in sorted({cover[offset] for kind, offset, _ in requested if kind == "load"}):
                if start not in live:
                    live[start] = reserve(VLEN)
                    bundles.append({"flow": [("add_imm", slab_ptr, slab_base, start)]})
                    bundles.append({"load": [("vload", live[start], slab_ptr)]})

            gather = []
            for lane, (kind, offset, mask) in enumerate(requested):
                if kind == "pointer":
                    bundles.append({"flow": [("add_imm", result + lane, slab_base, offset)]})
                else:
                    start = cover[offset]
                    gather.append(("^", result + lane, live[start] + offset - start, masks[mask]))
                    references[start] -= 1
            address = {"flow": [("add_imm", tree_ptr, tree_base, words[0])]}
            if gather:
                address["alu"] = gather
            bundles.append(address)
            if len(words) == VLEN:
                bundles.append({"store": [("vstore", tree_ptr, result)]})
            else:
                for lane, _ in enumerate(words):
                    store = {"store": [("store", tree_ptr, result + lane)]}
                    if lane + 1 < len(words):
                        store["flow"] = [("add_imm", tree_ptr, tree_ptr, 1)]
                    bundles.append(store)
            for start in tuple(live):
                if references[start] == 0:
                    address = live.pop(start)
                    free.update(range(address, address + VLEN))
        require(not live and not any(references.values()), "Unreleased backing scratch")
        return bundles, packets

    placement, placement_reads = write(fields)
    overwrite = setup + placement
    restore, restore_reads = write(originals)
    scratch = scratch_words(overwrite + restore)
    require(not (scratch & old_scratch), "Insertion overlaps original scratch")
    return Probe(
        tape[: after + 1] + overwrite + tape[after + 1 : restore_after + 1] + restore + tape[restore_after + 1 :],
        overwrite,
        restore,
        scratch,
        restore_reads,
    ), placement_reads


def verify(abi, kernel, probe, backing, fields, *, after, restore_after, seed):
    random.seed(seed)
    tree = abi.Tree.generate(kernel["forest_height"])
    inputs = abi.Input.generate(tree, kernel["batch_size"], kernel["rounds"])
    memory = abi.build_mem_image(tree, inputs)
    forest, slab, values = memory[4:7]
    entry = after + 1
    exit_cut = restore_after + 1
    placed = entry + len(probe.overwrite)
    restore_start = exit_cut + len(probe.overwrite)
    resume = restore_start + len(probe.restore)
    baseline, plain, cycles = replay(abi, kernel["instrs"], memory, [entry, exit_cut])
    final, cut, patched_cycles = replay(abi, probe.tape, memory, [entry, placed, restore_start, resume])
    require(plain[entry] == cut[entry], "Instrumentation changed the entry state")
    payload = {
        word: ((plain[entry][slab + offset] ^ mask) if kind == "load" else slab + offset)
        for word, (kind, offset, mask) in fields.items()
    }
    for cut_index, original_index in ((placed, entry), (restore_start, exit_cut)):
        expected = plain[original_index].copy()
        require(expected[4:7] == memory[4:7], "Header changed at lease boundary")
        for word, value in payload.items():
            require(expected[forest + word] == memory[forest + word], "Original tree changed")
            expected[forest + word] = value
            offset, mask = backing[word]
            require(
                (cut[cut_index][slab + offset] ^ mask) == memory[forest + word],
                f"Existing masked backing for tree word {word} failed",
            )
        require(cut[cut_index] == expected, f"Payload or unrelated memory differs at PC {cut_index}")
    require(cut[resume] == plain[exit_cut], "Complete memory differs at resume")
    require(final == baseline, "Complete final memory differs from the original tape")
    reference = memory[:]
    for _ in abi.reference_kernel2(reference, {}):
        pass
    output = slice(values if kernel["values_only"] else slab, values + kernel["batch_size"])
    require(final[output] == reference[output], "Results differ from the reference kernel")
    return {
        "seed": seed,
        "tree_base": forest,
        "slab_base": slab,
        "original_cycles": cycles,
        "instrumented_cycles": patched_cycles,
        "payload_fields_equal_at_both_boundaries": len(fields),
        "full_memory_at_resume_and_finish_equal": True,
        "reference_outputs_equal": True,
    }


def record_fields(placement):
    """The proposed 32 records, preserving the current masked D5 value representation."""
    fields = {}
    for row in range(32):
        bit = placement["changed_bit"]
        start = placement["base"] + 7 * row + ((row >> bit) & 1) * (placement["new_weight"] - placement["dense_weight"])
        for column in range(3):
            fields[start + column] = ("load", 24 + 3 * row + column, 0)
        for column in range(4):
            offset = 120 + 3 * (4 * row + 3 - column)
            fields[start + 3 + column] = ("pointer", offset, 0)
    return fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--seed", type=int, action="append")
    args = parser.parse_args()
    report = source_report(args.archive)
    kernel = json.loads((args.archive / "native.kernel.json").read_bytes())
    backing = report["placement_backing"]
    fields = record_fields(report["placement"])
    after, restore_after = report["first_lookup"] - 1, report["last_lookup"]
    probe, placement_reads = instrument_records(
        kernel["instrs"],
        backing,
        fields,
        tree_words=(1 << (kernel["forest_height"] + 1)) - 1,
        slab_words=2 * kernel["batch_size"],
        after=after,
        restore_after=restore_after,
    )
    result = {
        "tape_sha256": report["tape_sha256"],
        "lease_words": len(fields),
        "insert_after_original_bundles": [after, restore_after],
        "placement_read_starts": placement_reads,
        "backing_read_starts": probe.read_starts,
        "extra_scratch_words": len(probe.scratch),
        "extra_scratch_highest_address": max(probe.scratch),
        "overwrite": costs(probe.overwrite),
        "restore": costs(probe.restore),
        "total": costs(probe.overwrite + probe.restore),
        "replay": {
            name: [
                verify(abi, kernel, probe, backing, fields, after=after, restore_after=restore_after, seed=seed)
                for seed in (args.seed or [kernel["seed"]])
            ]
            for name, abi in (("upstream", upstream), ("local", local))
        },
    }
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
