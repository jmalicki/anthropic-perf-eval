"""Bind the ordinary R9 low-bit correction to both native raw-window consumers."""

import argparse
import gzip
import json
import random
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import product
from pathlib import Path

import problem as local
from upstream.tests import frozen_problem as frozen


def read(path):
    return json.loads(
        gzip.decompress(path.read_bytes())
        if path.suffix == ".gz"
        else path.read_bytes()
    )


def reg(name):
    _, value = name.split("v", 1)
    return int(value[: value.index("_")])


def args(op):
    return [arg["VReg"]["id"] for arg in op["srcs"] if "VReg" in arg]


def region(op, rnd, phase, opcode):
    loc = op.get("source_info") or {}
    return (
        loc.get("round") == rnd and loc.get("phase") == phase and op["opcode"] == opcode
    )


def bind(artifact, tape):
    ops = artifact["ssa_ops"]
    groups = {int(k): tuple(v) for k, v in artifact["vector_group_lanes"].items()}
    definitions = {reg(op["dest"]): op for op in ops if op.get("dest") is not None}
    by_id = {op["id"]: op for op in ops}
    reads = defaultdict(list)
    for op in ops:
        for value in args(op):
            reads[value].append(op)
    owners = {
        lane: (group, i)
        for group, lanes in groups.items()
        if group in definitions
        for i, lane in enumerate(lanes)
    }
    physical = {op["id"]: op for op in artifact["ops"] if op["opcode"] == "vload"}
    mapped = {}
    summary = []
    palette = set()
    scale = set()
    tail_weight = set()
    for group in range(32):
        packet = [
            op
            for op in ops
            if region(op, 9, "tree_access", "vload")
            and op["source_info"]["group"] == group
        ]
        assert len(packet) == 8
        ((address,),) = {tuple(op["dep_ids"]) for op in packet}
        low = by_id[address]
        assert region(low, 9, "tree_access", "multiply_add")
        bit8, minus_one, high_v = args(low)
        high = definitions[high_v]
        assert region(high, 9, "tree_access", "multiply_add")
        p7, multiplier, sel = args(high)
        early = definitions[sel]
        assert region(early, 9, "tree_access", "vselect")
        bit7, left, right = args(early)
        assert region(definitions[bit7], 7, "branch", "&")
        assert region(definitions[bit8], 8, "branch", "&")
        assert region(definitions[p7], 7, "tree_access", "multiply_add")
        assert reads[high_v] == [low]
        assert reads[sel] == [high]
        assert reads[bit8] == [low]
        (next_addr,) = reads[reg(low["dest"])]
        assert region(next_addr, 9, "branch", "multiply_add")
        assert low["source_info"]["group"] == group
        scale.add(multiplier)
        palette.update((left, right))
        tail_weight.add(minus_one)
        packet10 = [op for lane in groups[reg(next_addr["dest"])] for op in reads[lane]]
        assert len(packet10) == 8
        for rnd, address_owner, pack in ((9, low, packet), (10, next_addr, packet10)):
            local_dest = {}
            for op in pack:
                assert region(op, rnd, "tree_access", "vload")
                (arg,) = args(op)
                owner, item = owners[arg]
                assert owner == reg(address_owner["dest"])
                # The original packed node uses the last lane and no other
                # lane of the raw load reaches any SSA operand.
                result = reg(op["dest"])
                assert len(groups[result]) == 8
                used = [i for i, lane in enumerate(groups[result]) if reads[lane]]
                assert used == [7]
                (mix,) = reads[groups[result][7]]
                assert region(mix, rnd, "tree_access", "^")
                pos = physical[op["id"]]
                name, dst, ptr = pos["slot"]
                slot = (name, int(dst), int(ptr))
                assert list(slot) in tape[pos["cycle"]]["load"]
                key = pos["cycle"], slot
                assert key not in mapped
                mapped[key] = (rnd, group * 8 + item)
                local_dest[item] = int(dst) + 7
            assert len(local_dest) == 8
            target = [local_dest[i] for i in range(8)]
            summary.append(
                {
                    "group": group,
                    "round": rnd,
                    "original_lane_addresses": target,
                    "original_lane_row_contiguous": target
                    == list(range(target[0], target[0] + 8)),
                }
            )
    assert len(mapped) == 512
    assert len(palette) == 2 and len(scale) == len(tail_weight) == 1
    (weight,) = tail_weight
    assert len(reads[weight]) == 32
    assert all(len(reads[value]) == 32 for value in palette)
    padding = {}
    for op in ops:
        if not region(op, 7, "tree_access", "vload"):
            continue
        vector = reg(op["dest"])
        lanes = groups[vector]
        assert len(lanes) == 8
        assert [i for i, lane in enumerate(lanes) if reads[lane]] == [2]
        assert all(region(u, 7, "tree_access", "^") for u in reads[lanes[2]])
        (child_select,) = reads[vector]
        assert region(child_select, 8, "tree_access", "demanded_packet_select")
        # The high bit of the immediate denotes a tail selector; only the head
        # selector reads columns zero and one of every packet operand.
        assert child_select["srcs"][-1]["Imm"] in (0, 1)
        pos = physical[op["id"]]
        name, dst, ptr = pos["slot"]
        padding[pos["cycle"], (name, int(dst), int(ptr))] = (0, 1, 2)
    assert len(padding) == 256
    return mapped, summary, padding


def offsets(j, b7, b8, b9):
    """Return old and deferred window starts, independent of the Tree base."""
    d9 = 507 + 4 * j - 2 * b7
    d10 = 1023 + 8 * j - 4 * b7 - b9
    return (d9 - b8, d9, 7 - b8), (d10 - 2 * b8, d10, 7 - 2 * b8)


def prove_geometry():
    cases = 0
    for header in (7, 8):
        for j, b7, b8, b9 in product(range(128), (0, 1), (0, 1), (0, 1)):
            row9, row10 = offsets(j, b7, b8, b9)
            for old, new, lane in (row9, row10):
                assert header <= header + new <= header + 2047 - 8
                assert 0 <= lane < 8
                assert old + 7 == new + lane
            cases += 1
    return cases


def check_banked_windows(model, image, history):
    """Pack the displaced input column with explicit, restored memory effects."""
    bank = image[6] + 248  # This isolated fixture borrows one complete Values vector.
    packet, packed, saved = 80, 104, 48
    setup = [
        {
            "load": [
                ("const", 40 + lane, lane) for lane in range(first, min(first + 2, 8))
            ]
        }
        for first in range(1, 8, 2)
    ]
    setup.extend(
        [
            {"alu": [("+", lane, 0, 40 + lane) for lane in range(1, 8)]},
            {"load": [("vload", saved, 0)]},
        ]
    )
    tape = setup.copy()
    for stride, source, target in ((1, 24, 112), (2, 32, 120)):
        for i in range(7, -1, -1):
            bundle = {"load": [("vload", packet + i, source + i)]}
            if i < 7:
                # The next descending VLOAD overwrites this word. Bundle reads
                # take place first, so capture the earlier reaching version.
                bundle["store"] = [("store", i + 1, packet + i + 8 - stride)]
            tape.append(bundle)
        tape.extend(
            [
                {"store": [("store", 0, packet + 7 - stride)]},
                {"load": [("vload", packed, 0)]},
                {"flow": [("vselect", target, 16, packed, packet + 7)]},
            ]
        )
    tape.append({"store": [("vstore", 0, saved)]})
    issue = Counter(
        engine for bundle in tape for engine, slots in bundle.items() for _ in slots
    )
    assert issue == {"load": 26, "alu": 7, "store": 17, "flow": 2}
    for group in range(32):
        machine = model.Machine(
            image.copy(), tape, model.DebugInfo(scratch_map={}), n_cores=model.N_CORES
        )
        machine.enable_pause = False
        machine.enable_debug = False
        scratch = machine.cores[0].scratch
        scratch[0] = bank
        for lane in range(8):
            item = group * 8 + lane
            j = history[7, item, "idx"] - 127
            b7, b8, b9 = [
                2 * history[r, item, "idx"] + 2 - history[r + 1, item, "idx"]
                for r in (7, 8, 9)
            ]
            row9, row10 = offsets(j, b7, b8, b9)
            scratch[16 + lane] = b8
            scratch[24 + lane] = image[4] + row9[1]
            scratch[32 + lane] = image[4] + row10[1]
        machine.run()
        assert machine.mem == image
        for rnd, target in ((9, 112), (10, 120)):
            assert scratch[target : target + 8] == [
                history[rnd, group * 8 + lane, "node_val"] for lane in range(8)
            ]
    return {"groups": 32, "issues_for_one_group_with_setup": dict(issue)}


def check_reaching_windows(model, seed, tape, mapped, padding):
    random.seed(seed)
    tree = model.Tree.generate(10)
    case = model.Input.generate(tree, 256, 16)
    image = model.build_mem_image(tree, case)
    history = {}
    expected = list(model.reference_kernel2(image.copy(), history))[-1]
    seen = set()
    header = image[4]
    column_uses = Counter()
    bank = image[6] + 248
    bank_touches = []

    class Watch(model.Machine):
        def step(self, instr, core):
            for engine in ("load", "store"):
                for cmd, *args in instr.get(engine, ()):
                    if cmd == "const":
                        continue
                    if cmd in ("store", "vstore"):
                        addr = core.scratch[args[0]]
                    elif cmd == "load_offset":
                        addr = core.scratch[args[1] + args[2]]
                    else:
                        addr = core.scratch[args[1]]
                    width = 8 if cmd in ("vload", "vstore") else 1
                    if addr < bank + 8 and bank < addr + width:
                        key = core.pc - 1, (cmd, *args)
                        mask = padding.get(key)
                        if mask is not None:
                            assert all(addr + lane < bank for lane in mask)
                        effect = "padding" if mask is not None else "live"
                        bank_touches.append(
                            (core.pc - 1, engine, addr - bank, width, effect)
                        )
            for slot in instr.get("load", ()):
                site = core.pc - 1, tuple(slot)
                if site not in mapped:
                    continue
                rnd, item = mapped[site]
                j = history[7, item, "idx"] - 127
                b7, b8, b9 = [
                    2 * history[r, item, "idx"] + 2 - history[r + 1, item, "idx"]
                    for r in (7, 8, 9)
                ]
                old, new, lane = offsets(j, b7, b8, b9)[rnd - 9]
                assert site not in seen
                seen.add(site)
                assert core.scratch[slot[2]] == header + old, (
                    rnd,
                    item,
                    j,
                    b7,
                    b8,
                    b9,
                    core.scratch[slot[2]],
                    header + old,
                    header,
                )
                assert self.mem[header + new + lane] == history[rnd, item, "node_val"]
                column_uses[rnd, lane] += 1
            return super().step(instr, core)

    machine = Watch(
        image.copy(), tape, model.DebugInfo(scratch_map={}), n_cores=model.N_CORES
    )
    machine.enable_pause = False
    machine.enable_debug = False
    machine.run()
    assert len(seen) == len(mapped)
    assert [
        (engine, offset, width)
        for _, engine, offset, width, effect in bank_touches
        if effect == "live"
    ] == [("load", 0, 8), ("store", 0, 8)]
    assert machine.mem[: image[5]] == image[: image[5]]
    assert machine.mem[image[6] : image[6] + 256] == expected[image[6] : image[6] + 256]
    return {
        "model": model.__name__,
        "seed": seed,
        "checked_loads": len(seen),
        "columns": {
            f"R{r}.lane{lane}": n for (r, lane), n in sorted(column_uses.items())
        },
        "bank_touches": bank_touches,
        "banked_windows": check_banked_windows(model, image, history),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("kernel", type=Path)
    args = parser.parse_args()
    tape = read(args.kernel)["instrs"]
    mapped, rows, padding = bind(read(args.ssa), tape)
    replays = [
        check_reaching_windows(model, seed, tape, mapped, padding)
        for model in (frozen, local)
        for seed in (123, 9241)
    ]
    print(
        json.dumps(
            {
                "native_sha256": sha256(
                    json.dumps(tape, separators=(",", ":")).encode()
                ).hexdigest(),
                "geometry_cases": prove_geometry(),
                "groups": rows,
                "d7_loads_with_live_columns_0_1_2": len(padding),
                "raw_windows_after_all_d7_loads": sum(
                    cycle > max(t for t, _ in padding) for cycle, _ in mapped
                ),
                "replay": replays,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
