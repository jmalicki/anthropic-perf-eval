"""Diagnostic only: bind the observed 861 D5 to D6 group-0 child route."""

import argparse
from collections import Counter
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import random

from scripts.research.trace_public_861_layer_mix import PIN
from scripts.inspect_schedule import slot_effects
from solver.count_bounds.memory_effects import Base, Case, Epoch, Layout, Load, Route, Store
from solver.count_bounds.memory_provider import NativeMemory, Operand, Window, checked_provider, lower_frozen
from solver.count_bounds.providers import Port, Problem, Provider, Setup, Work, solve, validate_cover
from upstream.tests import frozen_problem as frozen
import problem as local


# These are trace descriptors. The archive's instruction tape remains an input.
EVEN = ((85, 0), (85, 1), (86, 0), (88, 0))
DEFAULT = ((86, 1), (87, 0), (89, 1), (89, 0))
OVERRIDE = ((87, 1), (88, 1), (90, 1), (90, 0))
SELECT_LANES = (3, 5, 0, 6, 1, 7, 2, 4)
SINKS = (176, 152, 200, 248)


def geometry(indices, values, name, discard):
    bank = indices + 11
    owned = ((bank - 1, bank + 14), *((values + d, values + d + 1) for d in SINKS))
    return Layout(name, values + 256, {"bank": bank, "values": values}, owned,
                  discard=owned if discard else ())


def observe(code, seeds):
    """Match real slots, actual addresses and the native XOR to the reference."""
    writes = {*EVEN, *DEFAULT, *OVERRIDE}
    later = set()
    actual_arms = set()
    table_writers = set()
    sink_successors = set()
    covered_reads = set()
    for seed in seeds:
        rng = random.Random(seed)
        tree = frozen.Tree(10, [rng.getrandbits(30) for _ in range(2047)])
        data = frozen.Input([0] * 256, [rng.getrandbits(30) for _ in range(256)], 16)
        binary = frozen.build_mem_image(tree, data)
        indices, values = binary[5:7]
        layout = geometry(indices, values, "frozen", True)
        bank = layout.bases["bank"]
        ref = {}
        expect = list(frozen.reference_kernel2(binary.copy(), ref))[-1]
        bias = frozen.HASH_STAGES[-1][1]

        class Trace(frozen.Machine):
            def step(self, bundle, core):
                pc = core.pc - 1
                reads, stores = bundle.get("load", ()), bundle.get("store", ())
                words = core.scratch
                for j, slot in enumerate(reads):
                    if slot[0] == "const":
                        continue
                    addr = words[slot[2] + (slot[3] if slot[0] == "load_offset" else 0)]
                    for word in range(addr, addr + (8 if slot[0] == "vload" else 1)):
                        if word in self.live:
                            later.add((pc, j))
                        if word in self.cover_live:
                            covered_reads.add((pc, j))
                for j, slot in enumerate(stores):
                    addr = words[slot[1]]
                    width = 8 if slot[0] == "vstore" else 1
                    for word in range(addr, addr + width):
                        if word in self.sinks and (pc, j) not in writes:
                            sink_successors.add((word - values, pc, j, slot[0]))
                            self.sinks.remove(word)
                        if (pc, j) in OVERRIDE and word - values in SINKS:
                            self.sinks.add(word)
                        if (pc, j) == (91, 1):
                            self.cover_live.add(word)
                        else:
                            self.cover_live.discard(word)
                        if (pc, j) in writes:
                            self.live.add(word)
                        else:
                            self.live.discard(word)
                    if (pc, j) in writes:
                        self.chosen[pc, j] = (addr, tuple(words[slot[2]:slot[2] + width]))
                if pc == 84:
                    self.mask = tuple(bool(words[330 + lane]) for lane in SELECT_LANES)
                    self.addresses = tuple(words[967:980])
                    table_writers.add(tuple(self.origin[i] for i in range(967, 980)))
                if pc == 91:
                    assert words[reads[1][2]] == bank
                    assert words[stores[1][1]] == bank - int(not self.mask[0])
                if pc == 92:
                    self.payload = tuple(words[85:93])
                    self.state = tuple(words[414:422])
                for engine, slots in bundle.items():
                    for j, slot in enumerate(slots):
                        dests, _ = slot_effects(engine, slot)
                        for addr, width in dests:
                            for lane in range(width):
                                self.origin[addr + lane] = (pc, engine, j, slot[0])
                super().step(bundle, core)

        trace = Trace(binary.copy(), code, frozen.DebugInfo({}))
        trace.enable_pause = trace.enable_debug = False
        trace.live, trace.cover_live, trace.sinks = set(), set(), set()
        trace.chosen, trace.origin = {}, {}
        trace.run()
        assert trace.cycle == 861 and trace.mem[values:values + 256] == expect[values:values + 256]
        assert not trace.sinks
        desired = []
        for i, flag in enumerate(trace.mask):
            if not i % 2:
                addr, packet = trace.chosen[EVEN[i // 2]]
                assert addr == bank + i - int(not flag)
                arms = packet[:2]
                desired.append(arms[int(not flag)])
            else:
                a0, default = trace.chosen[DEFAULT[i // 2]]
                a1, override = trace.chosen[OVERRIDE[i // 2]]
                assert a0 == bank + i and a1 == (bank + i if flag else values + SINKS[i // 2])
                arms = default + override
                desired.append(arms[int(flag)])
            parent = ref[5, i, "idx"]
            children = (tree.values[2 * parent + 1], tree.values[2 * parent + 2])
            assert any({a ^ mask for a in arms} == set(children) for mask in (0, bias))
            assert flag == bool(trace.state[i] & 1)
            assert trace.payload[i] ^ trace.state[i] == ref[6, i, "val"] ^ ref[6, i, "node_val"]
        assert tuple(desired) == trace.payload
        actual_arms.add(tuple(a - indices for a in trace.addresses))
    assert len(actual_arms) == 1 and later == {(91, 1)}
    return {"seeds": len(seeds), "address_table_relative_to_indices": next(iter(actual_arms)),
            "later_observed_reads": sorted(later),
            "following_owner_observed_reads": sorted(covered_reads),
            "values_sink_next_writers": sorted(sink_successors),
            "immediate_table_definitions": sorted(table_writers)}


def descriptor(sinks=SINKS):
    """Register exact overwrite order, including the cover in the reload packet."""
    bank = Base("bank")
    def where(off):
        return Base("bank", off)

    axis = tuple(f"predicate:{i}" for i in range(8))
    packet = tuple(Port(f"packet:{i}", "u32x8:observed-D5-child-order") for i in range(8))
    table = Port("address-table", "u32x13:two-overlapping-address-views")
    flags = Port("flags", "u32x8:physical-selector-order")
    selected = Port("selected-addresses", "u32x8")
    data = Port("cover-data", "u32x8")
    payload = Port("payload", "u32x8:child")
    state = Port("hash-state", "u32x8:C5-adjusted")
    mixed = Port("xor-output", "u32x8:hash-input")
    entry = Port("memory-entry", "memory-state")
    bases = Port("abi-bases", "u32x2:indices-and-values")

    symbols = {f"{i}:{j}": Operand(p, j) for i, p in enumerate(packet)
               for j in range(8 if not i % 2 else 2)}
    symbols.update({f"cover:{j}": Operand(data, j) for j in range(8)})
    addresses = {bank: Operand(table, 3)}
    events = {}
    result = []
    for i, key in enumerate(axis):
        addr_operand = Operand(selected, SELECT_LANES[i])
        if not i % 2:
            address = Case(key, (where(i - 1), where(i)))
            addresses[address] = addr_operand
            events[EVEN[i // 2]] = Store(f"wide:{i}", address, tuple(f"{i}:{j}" for j in range(8)))
            result.append(Case(key, (f"{i}:1", f"{i}:0")))
        else:
            home = where(i)
            address = Case(key, (Base("values", sinks[i // 2]), home))
            addresses[address] = addr_operand
            addresses[home] = Operand(table, SELECT_LANES[i])
            events[DEFAULT[i // 2]] = Store(f"default:{i}", home, (f"{i}:0",))
            events[OVERRIDE[i // 2]] = Store(f"override:{i}", address, (f"{i}:1",))
            result.append(Case(key, (f"{i}:0", f"{i}:1")))
    cover = Store("following-owner", events[85, 0].address, tuple(f"cover:{j}" for j in range(8)))
    grouped = tuple(tuple(events[pc, slot] for slot in range(2) if (pc, slot) in events)
                    for pc in range(85, 91))
    if sinks[2] == sinks[3]:
        # Both PC90 routes can use the same false sink in a reduced frame.
        grouped = (*grouped[:-1], *((op,) for op in grouped[-1]))
    reload = Load("bank-output", bank, 8)
    route = Route(dict.fromkeys(axis, 2), tuple(symbols), Epoch((), (grouped + ((reload, cover),),), ()),
                  {"bank-output": tuple(result)})
    return route, symbols, addresses, packet, table, flags, selected, data, payload, state, mixed, entry, bases


def bundles(engine, slots, capacity):
    return [{engine: slots[i:i + capacity]} for i in range(0, len(slots), capacity)]


def expected_effects(memory, layout, items, mask, following, *, route):
    """Independent physical oracle for the actual committed words."""
    bank, values = layout.bases["bank"], layout.bases["values"]
    result = list(memory)
    events = {}
    for i in range(8):
        flag = mask >> i & 1
        if i % 2:
            events[DEFAULT[i // 2]] = bank + i, items[i][:1]
            address = bank + i if flag else values + SINKS[i // 2]
            events[OVERRIDE[i // 2]] = address, items[i][1:2]
        else:
            events[EVEN[i // 2]] = bank + i - int(not flag), items[i]
    if route:
        for _, (address, payload) in sorted(events.items()):
            result[address:address + len(payload)] = payload
    # At the boundary, the second owner writes after reading the old bank.
    cover = bank - int(not mask & 1)
    result[cover:cover + 8] = following
    return result


def run_lowerings(registration, packet, table, flags, selected, data, state, mixed, layouts):
    """Build separate bank and scratch witnesses with all local setup paid."""
    address_offsets = (2, 4, 6, 0, 7, 1, 3, 5, -1)
    registers = {**{p: i * 8 for i, p in enumerate(packet)}, flags: 72, selected: 80,
                 table: 88, data: 104, state: 112, mixed: 120}
    bank_output, logical_flags, first, second, one = 128, 136, 144, 152, 160
    abi_base, offsets = 162, 168
    witnesses = {}
    for layout, isa in zip(layouts, (frozen, local)):
        relative_offsets = [11 + o for o in address_offsets] + [248, 176, 152, 200]
        constants = [("const", offsets + i, word) for i, word in enumerate(relative_offsets)]
        addr_alu = [("+", registers[table] + i, abi_base + int(i >= 9), offsets + i)
                    for i in range(len(relative_offsets))]
        setup = [*bundles("load", constants + [("const", one, 1)], 2), *bundles("alu", addr_alu, 12)]
        vselect = {"flow": [("vselect", registers[selected], registers[flags],
                             registers[table], registers[table] + 5)]}
        route_slots = lower_frozen(registration, registers, {"bank-output": bank_output})
        predicate = [("&", registers[flags] + lane, registers[state] + i, one)
                     for i, lane in enumerate(SELECT_LANES)]
        final = {"valu": [("^", registers[mixed], registers[state], bank_output)]}
        bank_code = [*setup, {"alu": predicate}, vselect, *route_slots, final]

        # Two contiguous child arms, keeping the exact same boundary cover
        # and predicate/address construction used by the following owner.
        inputs = [(i, registers[p]) for i, p in enumerate(packet)]
        # The independent witness owns scratch word 64 with its initial zero.
        first_arm = [("+", first + i, source + (i % 2), 64) for i, source in inputs]
        second_arm = [("+", second + i, source + int(not i % 2), 64) for i, source in inputs]
        lane_flags = [("&", logical_flags + i, registers[state] + i, one) for i in range(8)]
        copies = first_arm + second_arm
        next_owner = route_slots[-1]["store"]
        scratch_code = [*setup, {"alu": predicate}, vselect,
                        *bundles("alu", lane_flags + copies, 12),
                        {"flow": [("vselect", bank_output, logical_flags, first, second)],
                         "store": next_owner}, final]
        watch = 192
        watcher = {"load": [("vload", watch, registers[selected] + SELECT_LANES[0])]}
        for name, instructions in (("pinned", bank_code), ("scratch", scratch_code),
                                   ("pinned-observed", [*bank_code, watcher]),
                                   ("scratch-observed", [*scratch_code, watcher])):
            work = Counter()
            for issue in instructions:
                work.update({e: len(ops) for e, ops in issue.items()})
            witnesses[name] = (len(instructions), Work(**work))
            for mask in range(256):
                memory = [1234 + i for i in range(layout.size)]
                m = isa.Machine(memory.copy(), instructions, isa.DebugInfo({}))
                words = m.cores[0].scratch
                words[abi_base:abi_base + 2] = [layout.bases["bank"] - 11, layout.bases["values"]]
                items = [[1000 + 8 * i + j for j in range(8)] for i in range(8)]
                for i, p in enumerate(packet):
                    offset = registers[p]
                    words[offset:offset + 8] = items[i]
                following = list(range(2000, 2008))
                words[registers[data]:registers[data] + 8] = following
                live_state = [0x50505050 + ((mask >> i) & 1) for i in range(8)]
                words[registers[state]:registers[state] + 8] = live_state
                m.run()
                expected = [items[i][int(bool(mask >> i & 1) == bool(i % 2))] ^ live_state[i]
                            for i in range(8)]
                assert words[registers[mixed]:registers[mixed] + 8] == expected
                assert m.mem == expected_effects(memory, layout, items, mask, following,
                                                 route=name.startswith("pinned"))
                if name.endswith("-observed"):
                    assert words[watch:watch + 8] == following
    return witnesses


def compare():
    route, inputs, addr, packets, table, flags, ptr, cover, payload, state, mixed, entry, bases = descriptor()
    layouts = (geometry(2054, 2310, "frozen", True), geometry(2055, 2311, "eight-word", True))
    loose = Window("diagnostic-dead-bank-and-sinks", 0, 7, layouts, entry, "L")
    strict_layouts = tuple(geometry(i, v, name, False) for i, v, name in
                           ((2054, 2310, "frozen"), (2055, 2311, "eight-word")))
    strict = Window("protected-frame", 0, 7, strict_layouts, entry, "L")
    kwargs = dict(inputs=inputs, addresses=addr, outputs={"bank-output": payload},
                  machine=NativeMemory((1, 8), 2, 2))
    pinned = checked_provider("public-route", route, window=loose, **kwargs)
    refusal = checked_provider("public-route", route, window=strict, **kwargs)
    assert pinned.provider and refusal.provider is None
    # Indices may be dead at the values-only ABI exit. This stronger
    # intermediate diagnostic preserves the four Values slots until a
    # separately established final output owner takes over.
    values_live_layouts = tuple(replace(layout, discard=(layout.owned[0],)) for layout in layouts)
    values_live = checked_provider("public-values-live", route,
                                  window=replace(loose, layouts=values_live_layouts), **kwargs)
    assert values_live.provider is None and "unrestored live memory" in values_live.check.detail
    separated_epoch = replace(route, epoch=Epoch((), (route.epoch.members[0][:-1]
                                                       + ((route.epoch.members[0][-1][0],),),), ()))
    split = checked_provider("public-split", separated_epoch,
                             window=replace(loose, cover_after=6), **kwargs)
    assert split.provider is None and "pinned owner epoch" in split.check.detail

    mask = Setup("bit-mask-one", Work(load=1))
    address_table = Provider("materialize-address-table", (bases,), (table,), Work(alu=13, load=13))
    predicate = Provider("extract-physical-predicate", (state,), (flags,), Work(alu=8), (mask.id,))
    route_address = Provider("address-vselect", (flags, table), (ptr,), Work(flow=1))
    consumer = Provider("xor-consumer", (state, payload), (mixed,), Work(valu=1))
    # Keep the same boundary cover on the scratch alternative. It separately
    # extracts logical-order flags and copies the two child arms.
    scratch = Provider("scratch-route", (*packets, ptr, cover, state, entry),
                       (payload, loose.terminal("word")), Work(alu=24, flow=1, store=1))
    common = (address_table.id, predicate.id, route_address.id, consumer.id)
    p = Problem((*packets, state, cover, entry, bases), (mixed, loose.terminal("word")),
                (address_table, predicate, route_address, pinned.provider, consumer, scratch),
                (*common, scratch.id), (mask,))
    requested = (*common, pinned.provider.id)
    validate_cover(p, requested)
    scored = solve(p)
    witnesses = run_lowerings(pinned, packets, table, flags, ptr, cover, state, mixed, layouts)
    following = Port("following-owner-observation", "u32x8:cover-data")
    observer = Provider("observe-following-owner", (ptr, loose.terminal("word")), (following,), Work(load=1))
    expanded = replace(p, demanded=(*p.demanded, following), providers=(*p.providers, observer),
                       baseline=(*p.baseline, observer.id))
    extended = solve(expanded)
    by_id = {provider.id: provider for provider in expanded.providers}
    measured = {}
    for name, providers in (("pinned", requested), ("scratch", p.baseline),
                            ("pinned-observed", (*requested, observer.id)),
                            ("scratch-observed", expanded.baseline)):
        work = Counter(mask.work.__dict__)
        for identity in providers:
            work.update(by_id[identity].work.__dict__)
        cycles, emitted = witnesses[name]
        assert emitted == Work(**work)
        measured[name] = {"cycles": cycles, "work": emitted.__dict__, "realized": providers}
    return {"pinned_registration": pinned.check.status, "symbolic_cases": pinned.check.cases,
            "strict_registration": refusal.check.status, "strict_detail": refusal.check.detail,
            "values_live_registration": values_live.check.status, "values_live_detail": values_live.check.detail,
            "normalized_index_bank": [10, 25], "normalized_values_sinks": sorted(SINKS),
            "split_registration": split.check.status, "split_detail": split.check.detail,
            "requested": requested,
            "boundary_effects": ("LOAD of old bank", "VSTORE by following owner"),
            "witnesses": measured, "route_work": pinned.provider.work.__dict__,
            "common_setup_work": Work(load=14, alu=21, flow=1).__dict__,
            "unpinned": scored, "unpinned_with_following_owner_observer": extended}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--seeds", type=int, default=24)
    args = parser.parse_args()
    if args.seeds < 1:
        parser.error("--seeds must be positive")
    code = json.loads(args.archive.read_text())["instrs"]
    digest = hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()
    if digest != PIN:
        raise ValueError("expected pinned public 861 tape")
    print(json.dumps({"observed": observe(code, range(args.seeds)), "coverage": compare()}, indent=2))


if __name__ == "__main__":
    main()
