"""Recheck the memory-backed broadcasts on the original and R7-oracle calendars."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from pathlib import Path
import random
import sys

import problem
from upstream.tests import frozen_problem

from bank_calendar import SOURCES, find, matching, trace, wire
from scripts.research.frame_provenance import N, Word, bundle_effect, commit, constant
from scripts.research.frozen_region import FrozenRegion

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "dual16-anchor-retirement"))
import closure
from measure import report
from replay import concrete, filtered

ABI_SEEDS = (1, 67, 123, 9241)
BASE = 8
BANK = 7
RESTORE = (870, "store", 0)
ORACLE_SITES = (
    ((131, "valu", 0), 104, (96, 96, 97, 97, 100, 100, 102, 102)),
    ((129, "valu", 1), 126, (110, 110, 111, 111, 112, 112, 113, 113)),
)
OFFSET_CLOCKS = (80, 81, 82, 83, 84, 87, 88)
OFFSET_REGS = (BASE, *range(306, 313))


def counts(tape):
    return {e: sum(len(b.get(e, ())) for b in tape) for e in ("alu", "valu", "load", "store", "flow")}


def replay_original(tape):
    results = []
    for abi in (problem, frozen_problem):
        for seed in ABI_SEEDS:
            rng = random.Random(seed)
            tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            inp = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            memory = abi.build_mem_image(tree, inp)
            expected = list(abi.reference_kernel2(memory.copy()))[-1]
            machine = abi.Machine(memory.copy(), tape, abi.DebugInfo({}))
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            assert machine.mem[: memory[5]] == memory[: memory[5]]
            assert machine.mem[memory[6] :] == expected[memory[6] :]
            results.append([abi.__name__, seed, machine.cycle])
    return results


def fixed_calendar(tape):
    traces = [trace(tape, header) for header in (7, 8)]
    fixed = find(tape, traces)
    generous = find(tape, traces, ignore_load=True)
    prefix = next(t for t, b in enumerate(tape) if len(b.get("load", ())) < problem.SLOT_LIMITS["load"])
    assert not any(site["reload_slots"] or site["possible"] for site in fixed)
    assert max(site["latest"] for site in fixed) == 184
    return (
        traces,
        generous,
        dict(
            broadcasts=len(fixed),
            first_spare_load_tick=prefix,
            latest_safe_reload_tick=max(s["latest"] for s in fixed),
            widest_existing_address_match=max(s["max_lanes_without_frame"] for s in generous),
            frame_safe_candidates=sum(bool(s["possible"]) for s in generous),
        ),
    )


def one_bundle_witness(tape, generous):
    site = next(s for s in generous if s["ref"] == (129, "valu", 0))
    refill, bank, pointer, jobs = next(x for x in site["possible"] if x[:3] == (130, 7, 8))
    _, out, source = tape[129]["valu"][0]
    rows = [{e: list(slots) for e, slots in b.items()} for b in tape]
    del rows[129]["valu"][0]
    events = defaultdict(list)
    for lane, t, addr in jobs:
        rows[t].setdefault("store", []).append(["store", addr, source])
        events[t].append(("store", addr, bank + lane))
    rows.insert(refill, {"load": [["vload", out, pointer]]})
    events[refill].append(("load", pointer, bank))
    frames = [trace(rows, h, events).protected for h in (7, 8)]
    return rows, dict(
        site=site["ref"],
        earliest_reader=site["reader"],
        reload_before=refill,
        bank=bank,
        stores=jobs,
        source_producer=site["source"],
        counts=counts(rows),
        cycles=len(rows),
        frame_words=frames,
        replays=replay_original(rows),
        sha256=sha256(wire(rows)).hexdigest(),
    )


def trace_oracle(tape, header, bank_use):
    slab = header + 2047
    header_words = [16, 2047, 256, 10, header, slab, slab + 256, slab + 512][:header]
    initial = [constant(x) for x in header_words] + [Word(origin=i) for i in range(header, slab + 512)]
    input_values = {}
    injected = defaultdict(dict)
    by_tick = defaultdict(list)
    for ref in closure.replaced:
        by_tick[ref[0] + 1].append(ref)

    def capture(t, scratch, _):
        for ref, _, _ in ORACLE_SITES:
            if t == ref[0]:
                reg = closure.graph.slots[ref][2]
                input_values[reg] = scratch[reg].const
        for ref in by_tick[t]:
            injected[t].update({w: scratch[w] for w in closure.graph.write[ref]})

    closure.prove(closure.tape, header, observe=capture)
    assert all(v is not None for v in input_values.values())
    scratch = [constant(0)] * N
    memory = initial.copy()
    memory[slab : slab + 256] = [constant(0)] * 256
    for t, bundle in enumerate(tape):
        for word, value in injected.get(t, {}).items():
            scratch[word] = value
        for lane, addr, src in bank_use.get(t, ()):
            if lane is None:
                assert scratch[addr].const == header + BANK
                assert all(w.const == input_values[src] for w in memory[header + BANK : header + BANK + 8])
            else:
                assert scratch[addr].const == header + BANK + lane
                assert scratch[src].const == input_values[src]
        if t == RESTORE[0]:
            assert scratch[BASE].const == header + BANK
            assert scratch[1302:1310] == initial[header + BANK : header + BANK + 8]
        commit(bundle_effect(bundle, scratch, memory, tick=t), scratch, memory)
    assert memory[:slab] == initial[:slab]
    return dict(header=header, input_values=input_values, protected_words=slab)


def oracle_witness(profiles, keep):
    original = closure.tape
    graph = FrozenRegion(original, (), start=0, stop=len(original))
    visible = set(keep) | closure.replaced
    removed = {ref for ref, _, _ in ORACLE_SITES}
    assert removed <= keep
    assert RESTORE not in visible and closure.graph.slots[RESTORE] == ["vstore", BASE, 1302]
    assert all(r is not None and r in keep for r in closure.graph.read[RESTORE])
    addresses, final, footprint = closure.merge_profiles(profiles)
    demanded, _ = closure.frame_cover(addresses, final, footprint, closure.replaced)
    # Under the oracle, the only surviving demanded read of this bank is
    # the original backup at tick 22. No surviving original store touches it.
    for header, physical in profiles:
        for ref, bases in physical.items():
            if ref not in keep:
                continue
            slot = closure.graph.slots[ref]
            if ref[1] == "store":
                width = 8 if slot[0] == "vstore" else 1
                assert all(a + width <= header + BANK or a >= header + BANK + 8 for a in bases)
            elif ref[1] == "load":
                width = 8 if slot[0] == "vload" else 1
                if any(
                    (ref, lane) in demanded and any(header + BANK <= a + lane < header + BANK + 8 for a in bases)
                    for lane in range(width)
                ):
                    assert ref == (22, "load", 0)
    changes = defaultdict(lambda: defaultdict(list))
    for lane, tick in enumerate(OFFSET_CLOCKS, 1):
        word = OFFSET_REGS[lane]
        death = next((r[0] for r in graph.writers[word] if r in visible and r[0] >= tick), len(original))
        assert death > 113
        assert not any(r in visible and tick < r[0] <= death for r in graph.readers[word])
        changes[tick]["flow"].append(["add_imm", word, BASE, lane])
    bank_use = defaultdict(list)
    for ref, reload, dates in ORACLE_SITES:
        tick, _, _ = ref
        opcode, dst, value = closure.graph.slots[ref]
        assert opcode == "vbroadcast"
        for word in range(dst, dst + 8):
            assert not any(r in visible - {ref} and reload <= r[0] <= tick for r in graph.writers[word])
            assert not any(r in visible - {ref} and reload < r[0] <= tick for r in graph.readers[word])
        for lane, t in enumerate(dates):
            assert graph.source(value, t) == graph.source(value, tick)
            changes[t]["store"].append(["store", OFFSET_REGS[lane], value])
            bank_use[t].append((lane, OFFSET_REGS[lane], value))
        changes[reload]["load"].append(["vload", dst, BASE])
        bank_use[reload].append((None, BASE, value))
    tape = filtered((keep - removed) | {RESTORE})
    for t, engines in changes.items():
        for e, slots in engines.items():
            tape[t].setdefault(e, []).extend(slots)
            assert len(tape[t][e]) <= problem.SLOT_LIMITS[e]
    frames = [trace_oracle(tape, h, bank_use) for h in (7, 8)]
    replays = []
    for abi in (problem, frozen_problem):
        for seed in ABI_SEEDS:
            concrete(abi, seed, tape, closure.replaced)
            replays.append([abi.__name__, seed, len(tape)])
    return tape, dict(
        mode="32 supplied exact R7 vectors",
        sites=ORACLE_SITES,
        restore=RESTORE,
        offset_clocks=OFFSET_CLOCKS,
        offset_registers=OFFSET_REGS,
        base_counts=closure.totals(keep)["issues"],
        counts=counts(tape),
        frames=frames,
        replays=replays,
        cycles=len(tape),
        sha256=sha256(wire(tape)).hexdigest(),
    )


def early_port(traces, profiles, keep):
    """Why the load holes at tick 126 do not yield a free broadcast."""
    tape = closure.tape
    close = 126
    fixed_store_ticks = tuple(range(118, close))
    # With STOREs retained, both lanes written at each of those ticks
    # replace earlier prepared data, even if no old LOAD result is used.
    assert all(len(tape[t]["store"]) == problem.SLOT_LIMITS["store"] for t in fixed_store_ticks)
    paid = [
        problem.SLOT_LIMITS["store"] - sum((t, "store", i) in keep for i in range(len(b.get("store", ()))))
        for t, b in enumerate(tape)
    ]
    demands, final, footprint = closure.merge_profiles(profiles)
    live, _ = closure.frame_cover(demands, final, footprint, closure.replaced)
    retained_address_lanes = {}
    for bank in (7, 71):
        for header, addresses in profiles:
            for lane, t in enumerate(fixed_store_ticks):
                writers = {
                    r
                    for r, words in addresses.items()
                    if r[0] == t and r[1] == "store" and words == {header + bank + lane}
                }
                assert len(writers) == 1 and not writers & keep
        backups = {
            ref[0]
            for header, addresses in profiles
            for ref, bases in addresses.items()
            if ref[1] == "load"
            and any(
                (ref, lane) in live and any(header + bank <= a + lane < header + bank + 8 for a in bases)
                for lane in range(8 if closure.graph.slots[ref][0] == "vload" else 1)
            )
        }
        assert len(backups) == 1
        start = next(iter(backups))
        lanes = []
        for lane in range(8):
            addresses = []
            for tick in range(start, close):
                regs = traces[0].addresses[tick][bank + lane] & traces[1].addresses[tick][bank + lane]
                regs = {r for r in regs if closure.graph.source(r, tick) in keep}
                if regs:
                    addresses.append((tick, min(regs)))
            lanes.append(addresses)
        retained_address_lanes[str(bank)] = len(matching(lanes, paid))
    assert retained_address_lanes == {"7": 1, "71": 1}
    return dict(
        freed_load_tick=close,
        original_bank_overwrites=fixed_store_ticks,
        retained_address_lanes=retained_address_lanes,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-tapes", type=Path, help="fresh directory for both exact instruction lists")
    args = parser.parse_args()
    traces, candidates, complement = fixed_calendar(closure.tape)
    dual16 = json.loads(gzip.decompress(Path(SOURCES["887"]).read_bytes()))
    _, _, dual16_summary = fixed_calendar(dual16)
    assert complement["frame_safe_candidates"] == 5 and dual16_summary["frame_safe_candidates"] == 0
    profiles = [(h, closure.sym(h)) for h in (7, 8)]
    _, _, keep = report(profiles)
    fixed_holes = {r[0] for r in closure.closed if r[1] == "load"}
    oracle_holes = {r[0] for r in closure.graph.slots.keys() - keep if r[1] == "load"}
    windows = [
        {
            "ref": s["ref"],
            "first_reader": s["reader"],
            "reload_ticks": sorted({r[0] for r in s["possible"]}),
            "fixed_store_cut_overlap": sorted({r[0] for r in s["possible"]} & fixed_holes),
            "whole_frame_cut_overlap": sorted({r[0] for r in s["possible"]} & oracle_holes),
        }
        for s in candidates
        if s["possible"]
    ]
    assert not any(w["fixed_store_cut_overlap"] or w["whole_frame_cut_overlap"] for w in windows)
    direct, direct_receipt = one_bundle_witness(closure.tape, candidates)
    conditional, conditional_receipt = oracle_witness(profiles, keep)
    result = dict(
        source_sha256=sha256(wire(closure.tape)).hexdigest(),
        source_counts=counts(closure.tape),
        fixed_calendar={"889": complement, "887": dual16_summary},
        existing_address_windows=windows,
        tick126=early_port(traces, profiles, keep),
        native=direct_receipt,
        conditional=conditional_receipt,
    )
    if args.write_tapes:
        args.write_tapes.mkdir()
        for name, tape in (("native-890", direct), ("oracle-889", conditional)):
            (args.write_tapes / f"{name}.json.gz").write_bytes(gzip.compress(wire(tape), mtime=0))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
