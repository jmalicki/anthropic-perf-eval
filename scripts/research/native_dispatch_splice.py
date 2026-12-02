"""Fixed-image 895 group-23 jump splice; experimental, not a compiler pass.

This requires the exact archived SSA/kernel pair checked by analyze().  The
scratch proof uses the unmodified schedule as a conservative lifetime envelope,
including full vector vselect footprints. The memory lifetime check assumes
the two standard disjoint index/value layouts and single-core execution.
"""

import json
from pathlib import Path
from scripts.research.native_dispatch_bound import analyze
from scripts.research.native_dispatch_pair import materialize_from_bits


def splice(fixture):
    fixture_path = Path(fixture)
    schedule = json.loads((fixture_path / "graded.ssa.json").read_text())
    kernel = json.loads((fixture_path / "graded.kernel.json").read_text())
    audit = analyze(
        fixture_path / "graded.ssa.json", fixture_path / "graded.kernel.json"
    )
    candidate = next(row for row in audit["candidates"] if row["group"] == 23)
    next_candidate = next(row for row in audit["candidates"] if row["group"] == 24)
    ssa = {operation["id"]: operation for operation in schedule["ssa_ops"]}
    definitions = {
        int(operation["dest"][1:].split("_")[0]): operation
        for operation in schedule["ssa_ops"]
        if operation.get("dest")
    }
    physical_ops = {operation["id"]: operation for operation in schedule["ops"]}
    predicate_vregs = candidate["bit_vregs"]
    predicate_addresses = [
        schedule["vreg_to_addr"][f"VReg {{ id: {value}, width: Vector }}"]
        for value in predicate_vregs
    ]
    cut_cycle = max(ssa[index]["cycle"] for index in candidate["old_load_ops"]) + 1
    capture_cycle = min(ssa[index]["cycle"] for index in candidate["old_select_ops"])
    assert (cut_cycle, capture_cycle) == (831, 787)
    # The table moves from original group loads at 827..830 to the cut.
    # Prove the intervening stores use values_p + 48/72, conditional on
    # the two official layouts' values_p == indices_p + 256 contract.
    first_load = min(ssa[index]["cycle"] for index in candidate["old_load_ops"])
    stores = [
        operation
        for operation in schedule["ops"]
        if operation["engine"] == "store"
        and first_load <= operation["cycle"] < cut_cycle
    ]
    assert [
        (operation["cycle"], operation["id"], operation["opcode"])
        for operation in stores
    ] == [
        (829, 13417, "vstore"),
        (830, 13420, "vstore"),
    ]
    offsets = []
    for store in stores:
        source = ssa[store["id"]]["srcs"][0]["VReg"]["id"]
        add = definitions[source]
        assert add["opcode"] == "+" and len(add["srcs"]) == 2
        left, right = [entry["VReg"]["id"] for entry in add["srcs"]]
        pointer = definitions[left]
        constant = definitions[right]
        assert pointer["opcode"] == "load" and constant["opcode"] == "const_choice"
        header_id = pointer["srcs"][0]["VReg"]["id"]
        header = definitions[header_id]
        assert header["opcode"] in ("const", "const_choice") and header["srcs"] == [
            {"Imm": 6}
        ]
        offsets.append(constant["srcs"][0]["Imm"])
    assert offsets == [48, 72] and all(256 + off >= 248 for off in offsets)
    events = [[] for _ in range(1536)]
    for operation in schedule["ops"]:
        reads = set(operation["reads"])
        writes = set(operation["writes"])
        if operation["engine"] == "flow" and operation["opcode"] == "vselect":
            dest, cond, left, right = map(int, operation["slot"][1:])
            writes.update(range(dest, dest + 8))
            for base in (cond, left, right):
                reads.update(range(base, base + 8))
        for address in reads | writes:
            events[address].append(
                (operation["cycle"], address in reads, address in writes)
            )
    for word_events in events:
        word_events.sort()

    def available(start, end):
        result = []
        for address, word_events in enumerate(events):
            if any(start <= cycle < end for cycle, _, _ in word_events):
                continue
            future = [
                (cycle, is_read, is_write)
                for cycle, is_read, is_write in word_events
                if cycle >= end
            ]
            if future and any(
                is_read for cycle, is_read, is_write in future if cycle == future[0][0]
            ):
                continue
            result.append(address)
        return set(result)

    # The two unsaved vectors must remain bit-identical until the cut.
    for value, addr in (
        (predicate_vregs[0], predicate_addresses[0]),
        (predicate_vregs[2], predicate_addresses[2]),
    ):
        born = definitions[value]["cycle"]
        assert all(
            not any(
                born < cycle < cut_cycle and is_write
                for cycle, is_read, is_write in events[address]
            )
            for address in range(addr, addr + 8)
        )
    born = definitions[predicate_vregs[1]]["cycle"]
    assert all(
        not any(
            born < cycle < capture_cycle and is_write
            for cycle, is_read, is_write in events[address]
        )
        for address in range(predicate_addresses[1], predicate_addresses[1] + 8)
    )
    base_vreg = candidate["base_vreg"]
    base_address = schedule["vreg_to_addr"][
        f"VReg {{ id: {base_vreg}, width: Vector }}"
    ]
    assert base_address == 329
    base_born = definitions[base_vreg]["cycle"]
    assert not any(
        base_born < cycle < 829 and is_write
        for cycle, is_read, is_write in events[base_address]
    )

    capture_available = available(capture_cycle, cut_cycle)
    scratch_available = set(available(cut_cycle, cut_cycle))
    # New address-setup reads are absent from the original event inventory.
    protected_base = set(range(base_address, base_address + 8))
    capture_available.difference_update(protected_base)
    scratch_available.difference_update(protected_base)

    def takeblock(pool, width=8):
        for index in range(0, 1536):
            if set(range(index, index + width)) <= pool:
                pool.difference_update(range(index, index + width))
                return index
        raise RuntimeError("no contiguous scratch block")

    # The injected copy reads these eight words, even if the old schedule does not.
    capture_available.difference_update(
        range(predicate_addresses[1], predicate_addresses[1] + 8)
    )
    saved = takeblock(capture_available)
    # reserve preserved input, all output words, and the saved vector regardless of free analysis
    output_addresses = [
        schedule["vreg_to_addr"][f"VReg {{ id: {value}, width: Scalar }}"]
        for row in candidate["field_vregs"]
        for value in row
    ]
    for address in (
        output_addresses
        + list(range(saved, saved + 8))
        + [
            value + index
            for value in (predicate_addresses[0], predicate_addresses[2])
            for index in range(8)
        ]
    ):
        scratch_available.discard(address)
    # Reserve table and pointer registers for their earlier lifetimes.
    early_held = set(range(saved, saved + 8)) | set(output_addresses)
    early_held.update(range(predicate_addresses[1], predicate_addresses[1] + 8))
    for predicate_address in (predicate_addresses[0], predicate_addresses[2]):
        early_held.update(range(predicate_address, predicate_address + 8))
    early_pointers = available(788, cut_cycle) & scratch_available
    early_pointers.difference_update(early_held)
    pointer_registers = [takeblock(early_pointers, 1) for _ in range(3)]
    scratch_available.difference_update(pointer_registers)
    early_table = available(829, cut_cycle) & scratch_available
    early_table.difference_update(early_held)
    table_address = takeblock(early_table, 24)
    scratch_available.difference_update(range(table_address, table_address + 24))
    early_zero = available(830, cut_cycle) & scratch_available
    early_zero.difference_update(early_held)
    zero_address = takeblock(early_zero, 1)
    scratch_available.discard(zero_address)
    early_constants = available(827, cut_cycle) & scratch_available
    early_constants.difference_update(early_held)
    constant_address = takeblock(early_constants, 1)
    scratch_available.discard(constant_address)
    early_two = available(802, cut_cycle) & scratch_available
    early_two.difference_update(early_held)
    two_address = takeblock(early_two, 1)
    scratch_available.discard(two_address)
    early_broadcast = available(806, cut_cycle) & scratch_available
    early_broadcast.difference_update(early_held)
    broadcast_address = takeblock(early_broadcast, 8)
    scratch_available.difference_update(range(broadcast_address, broadcast_address + 8))
    scratch_map = {0: zero_address, 9: constant_address, 10: two_address}
    for index in range(8):
        scratch_map[160 + index] = broadcast_address + index
    for index in range(24):
        scratch_map[32 + index] = table_address + index

    def bind(value, width):
        address = takeblock(scratch_available, width)
        for index in range(width):
            scratch_map[value + index] = address + index

    bind(1, 8)
    bind(96, 20)
    bind(168, 8)
    for index, address in enumerate(output_addresses):
        scratch_map[64 + index] = address
    for index, address in enumerate(
        (predicate_addresses[0], saved, predicate_addresses[2])
    ):
        for j in range(8):
            scratch_map[128 + 8 * index + j] = address + j
    base = cut_cycle

    def translate_slot(slot, engine):
        op, *operands = slot
        if engine == "alu":
            return (op, *(scratch_map[address] for address in operands))
        if engine == "valu":
            return (op, *(scratch_map[address] for address in operands))
        if engine == "load":
            return (op, scratch_map[operands[0]], *operands[1:])
        if engine == "flow" and op == "jump_indirect":
            return (op, scratch_map[operands[0]])
        return tuple(slot)

    # Each source is an SSA-proved bit, so the formed key is already 0..7.
    # Replace masked aliases with the corresponding key lanes and coissue
    # their target constants with the preceding FMA.
    logical_fragment = list(materialize_from_bits(base - 5, True)[1:])
    normalization = logical_fragment.pop(3)
    assert len(normalization["alu"]) == 8 and "load" not in logical_fragment[2]
    logical_fragment[2] = dict(logical_fragment[2], load=normalization["load"])
    doubles = logical_fragment[3:6]
    multiply = {
        "alu": [("*", 104 + index, 1 + 2 * index, 9) for index in range(4)],
        "load": doubles[0]["load"],
    }
    logical_fragment[3:6] = [multiply]
    assert logical_fragment[0]["valu"][0][0] == "vbroadcast"
    logical_fragment.pop(0)
    aliases = dict(zip(range(96, 104), (1, 3, 5, 7, 2, 4, 6, 8)))
    fragment = []
    for bundle in logical_fragment:
        translated = {}
        for engine, slots in bundle.items():
            remapped = []
            for slot in slots:
                if engine == "alu":
                    slot = (
                        slot[0],
                        slot[1],
                        *(aliases.get(value, value) for value in slot[2:]),
                    )
                remapped.append(translate_slot(slot, engine))
            translated[engine] = remapped
        fragment.append(translated)
    # One original VLOAD moves later than the same-bundle VSTORE. The
    # group's proved record range is indices+[224,252], while the store
    # targets values+[64,71] = indices+[320,327] in both standard layouts.
    assert {11972, 11974, 11976, 11978, 11980, 11982} <= set(
        next_candidate["old_load_ops"]
    )
    assert next_candidate["record_offsets"] == [245 - 3 * index for index in range(8)]
    for store_id, store_cycle, offset in (
        (13419, cut_cycle, 64),
        (13418, cut_cycle + 1, 56),
    ):
        later_store = ssa[store_id]
        assert later_store["cycle"] == store_cycle and later_store["opcode"] == "vstore"
        store_address = later_store["srcs"][0]["VReg"]["id"]
        store_add = definitions[store_address]
        pointer_id, offset_id = [entry["VReg"]["id"] for entry in store_add["srcs"]]
        assert store_add["opcode"] == "+" and definitions[offset_id]["srcs"] == [
            {"Imm": offset}
        ]
        pointer = definitions[pointer_id]
        assert pointer["opcode"] == "load"
        assert definitions[pointer["srcs"][0]["VReg"]["id"]]["srcs"] == [{"Imm": 6}]
        assert 245 + 7 < 256 + offset
    # Fuse the original cut bundle into common pre-dispatch work. Both
    # delayed operations read values before their original same-bundle writers.
    # Case targets can read any of the 24 resident table words. Preserve
    # every one, not just the record selected by a sampled control path.
    moved_writes = set().union(
        *(
            set(operation["writes"])
            for operation in schedule["ops"]
            if operation["cycle"] in (cut_cycle, cut_cycle + 1, cut_cycle + 2)
        )
    )
    for operation in schedule["ops"]:
        if (
            operation["cycle"] in (cut_cycle, cut_cycle + 1, cut_cycle + 2)
            and operation["engine"] == "flow"
            and operation["opcode"] == "vselect"
        ):
            destination = int(operation["slot"][1])
            moved_writes.update(range(destination, destination + 8))
    assert not moved_writes.intersection(range(table_address, table_address + 24))
    placements_path = (
        Path(__file__).resolve().parents[2]
        / "docs/research/native-dispatch/fusion-placements.json"
    )
    placement_rows = json.loads(placements_path.read_text())
    target_ticks = {
        (engine, tuple(slot)): tick for engine, slot, tick in placement_rows
    }
    assert len(target_ticks) == len(placement_rows) == 64
    fusion_placements = []
    for source_offset in range(3):
        for engine, slots in kernel["instrs"][cut_cycle + source_offset].items():
            for entry in slots:
                slot = tuple(entry)
                target_tick = target_ticks.pop((engine, slot))
                assert 0 <= target_tick <= 5
                fragment[target_tick].setdefault(engine, []).append(slot)
                fusion_placements.append((source_offset, target_tick, engine, slot))
    assert not target_ticks
    assert all(
        len(slots) <= {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}[engine]
        for bundle in fragment
        for engine, slots in bundle.items()
    )
    remove = {
        index
        for index in candidate["old_select_ops"]
        + [candidate["address_op"]]
        + candidate["old_load_ops"]
    }
    image = []
    for cycle, original_bundle in enumerate(kernel["instrs"]):
        if cycle == cut_cycle:
            image.extend(fragment)
        bundle = {
            engine: [tuple(entry) for entry in slots]
            for engine, slots in original_bundle.items()
        }
        for index in remove:
            operation = physical_ops[index]
            if operation["cycle"] == cycle:
                slot = tuple(
                    int(value) if isinstance(value, str) and value.isdigit() else value
                    for value in operation["slot"]
                )
                bundle[operation["engine"]].remove(slot)
        if cycle == capture_cycle:
            assert not bundle.get("flow")
            source = predicate_addresses[1]
            bundle["flow"] = [("vselect", saved, source, source, source)]
        if cycle in (788, 789, 828):
            assert not bundle.get("flow")
            index = {788: 0, 789: 1, 828: 2}[cycle]
            bundle["flow"] = [
                (
                    "add_imm",
                    pointer_registers[index],
                    base_address,
                    (-21, -13, -5)[index],
                )
            ]
        if cycle == 802:
            assert len(bundle.get("load", [])) < 2
            bundle.setdefault("load", []).append(("const", two_address, 2))
        if cycle == 806:
            assert len(bundle.get("valu", [])) < 6
            bundle.setdefault("valu", []).append(
                ("vbroadcast", broadcast_address, two_address)
            )
        if cycle == 827:
            assert not bundle.get("load")
            bundle["load"] = [
                ("const", constant_address, 8),
            ]
        if cycle == 829:
            assert not bundle.get("load")
            bundle["load"] = [
                ("vload", table_address, pointer_registers[0]),
                ("vload", table_address + 8, pointer_registers[1]),
            ]
        if cycle == 830:
            assert not bundle.get("load")
            bundle["load"] = [
                ("vload", table_address + 16, pointer_registers[2]),
                ("const", zero_address, 0),
            ]
        if cycle not in (cut_cycle, cut_cycle + 1, cut_cycle + 2):
            image.append({engine: slots for engine, slots in bundle.items() if slots})
    assert len(image) == 1154 and len(kernel["instrs"]) == 895
    return image, {
        "cut": cut_cycle,
        "capture": capture_cycle,
        "saved": saved,
        "fields": output_addresses,
        "fusion_placements": fusion_placements,
        "base_pc": base,
        "extra_dynamic_cycles": 7,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture")
    parser.add_argument("output")
    operands = parser.parse_args()
    image, meta = splice(operands.fixture)
    kernel = json.loads((Path(operands.fixture) / "graded.kernel.json").read_text())
    kernel["instrs"] = image
    with open(operands.output, "w") as output:
        json.dump(kernel, output)
    print(json.dumps(meta, sort_keys=True))
