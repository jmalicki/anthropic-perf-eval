"""Apply a resident scalar to the independently certified #774 bank witnesses."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
import random
from pathlib import Path
import sys

from scripts.research.affine_select_repack import issue, phased_slots
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, verify_reference
from scripts.research.frozen_region import FrozenRegion
from scripts.research.resident_splat import place_reload
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms


def digest(tape):
    return sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()


def load(path):
    with gzip.open(path, "rt") as stream:
        code = json.load(stream)
    return code["instrs"] if isinstance(code, dict) else code


def ref(tape, tick, engine, op):
    [index] = [i for i, slot in enumerate(tape[tick][engine]) if slot == op]
    return tick, engine, index


def transplant(code, refill, destination, address, stores, *, reserved=(), logical_base=None):
    load_ref = ref(code, refill, "load", ["vload", destination, address])
    store_refs = [ref(code, tick, "store", ["store", bank_ptr, source]) for tick, bank_ptr, source in stores]
    candidate = next(place_reload(code, load_ref, store_refs, reserved=reserved), None)
    if candidate is None and logical_base is not None:
        candidate = next(place_reload(code, load_ref, store_refs, reserved=reserved, logical_base=logical_base), None)
    if candidate is None:
        return None, {"refill": load_ref, "fixed_placement": False}
    placement, rebuilt = candidate
    return rebuilt, {
        "refill": load_ref,
        "operand": placement.arm,
        "resident": placement.resident,
        "scalar": placement.scalar,
        "ignored_lane": placement.unused_memory_lane,
        "dropped_store": store_refs[placement.unused_memory_lane],
        "logical_scratch_size": placement.scratch_size,
    }


def report(code):
    counts = Counter(e for b in code for e, slots in b.items() for _ in slots)
    return {"issues": counts, "lanes": counts["alu"] + 8 * counts["valu"], "tape_sha256": digest(code)}


def conditional_compare(original, before, after, roots, relocated, meta):
    def groups(tape):
        ops = checked_ops(dict(meta, instrs=tape))
        return dict(phased_slots(ops, [op.cycle for op in ops]))

    actual = groups(original)
    before_b, after_b = groups(before), groups(after)
    reports = []
    for layout in checked_layouts(meta):
        terms = AliasTerms()
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * 1536
        grants = {}
        for t, slots in actual.items():
            issue(terms, memory, scratch, slots)
            if t in roots:
                grants[t] = {w: scratch[w] for w in roots[t]}

        memories = []
        for rows, mapping in ((before_b, {}), (after_b, relocated)):
            memory = _WrittenMemory(terms, layout.header())
            scratch = [terms.const(0)] * 1536
            for t in range(len(before)):
                issue(terms, memory, scratch, rows.get(t, ()))
                for w, value in grants.get(t, {}).items():
                    scratch[mapping.get(t, {}).get(w, w)] = value
            memories.append(memory)
        a, b = memories
        addresses = a.written | b.written
        assert all(a.load(terms.const(w)) == b.load(terms.const(w)) for w in addresses)
        reports.append(
            {"header": layout.forest_p, "written_union_words": len(addresses), "granted_vectors": len(grants)}
        )
    return reports


def reallocate(code, size, roots):
    logical = [{engine: list(slots) for engine, slots in bundle.items()} for bundle in code]
    first = {}
    for tick, words in roots.items():
        slots = logical[tick].setdefault("load", [])
        first[tick] = len(slots)
        # The placeholder reserves the write and directs the allocator. It is
        # removed before emission and replaced only by the external grant.
        slots.extend(["const", word, 0] for word in words)
    layout = ScratchLayout(logical, size)
    physical = layout.lower(allocate(layout, 1536, repack_one=True))
    checked = verify_versions(logical, physical, size, 1536)
    relocated = {}
    for tick, words in roots.items():
        slots = physical[tick]["load"]
        relocated[tick] = dict(zip(words, (slot[1] for slot in slots[first[tick] :]), strict=True))
        del slots[first[tick] :]
        if "load" not in code[tick]:
            del physical[tick]["load"]
    return physical, relocated, checked


def conditional_frame(bank, code, roots, relocated):
    results = []
    for header in (7, 8):
        exact_sets = {}

        def capture(tick, scratch, _):
            if tick - 1 in roots:
                exact_sets[tick] = {relocated[tick - 1][word]: scratch[word] for word in roots[tick - 1]}

        bank.closure.prove(bank.closure.tape, header, observe=capture)

        def inject(tick, scratch, _):
            for word, value in exact_sets.get(tick, {}).items():
                scratch[word] = value

        results.append(bank.closure.prove(code, header, observe=inject))
    return results


def conditional_replays(bank, code, roots, relocated):
    rows = []
    for abi in (bank.problem, bank.frozen_problem):
        for seed in bank.ABI_SEEDS:
            rng = random.Random(seed)
            tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            inp = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            original = abi.build_mem_image(tree, inp)
            exact = {}

            class Source(abi.Machine):
                def step(self, bundle, core):
                    tick = self.cycle
                    super().step(bundle, core)
                    if tick in roots:
                        exact[tick] = {relocated[tick][w]: core.scratch[w] for w in roots[tick]}

            class Target(abi.Machine):
                def step(self, bundle, core):
                    tick = self.cycle
                    super().step(bundle, core)
                    for w, value in exact.get(tick, {}).items():
                        core.scratch[w] = value

            old = Source(original.copy(), bank.closure.tape, abi.DebugInfo({}))
            new = Target(original.copy(), code, abi.DebugInfo({}))
            old.enable_pause = old.enable_debug = new.enable_pause = new.enable_debug = False
            old.run()
            new.run()
            expected = list(abi.reference_kernel2(original.copy()))[-1]
            assert old.mem == new.mem and old.cycle == new.cycle == len(code)
            assert new.mem[: original[5]] == original[: original[5]]
            assert new.mem[original[6] :] == expected[original[6] :]
            rows.append([abi.__name__, seed, new.cycle])
    return rows


def study(bank_checkout, bank_tapes):
    study_dir = bank_checkout / "docs/research/memory-broadcast-calendar"
    sys.path.insert(0, str(study_dir))
    import verify as bank

    receipt = json.loads((study_dir / "receipt.json").read_text())
    original = bank.closure.tape
    meta = {"forest_height": 10, "batch_size": 256, "rounds": 16}
    native = load(bank_tapes / "native-890.json.gz")
    info = receipt["native"]
    assert digest(native) == info["sha256"]
    t, eng, i = info["site"]
    _, dest, source = original[t][eng][i]
    refill = info["reload_before"]
    [[_, dst, native_pointer]] = native[refill]["load"]
    assert dst == dest
    native_after, offer = transplant(
        native,
        refill,
        dest,
        native_pointer,
        [(tick, address, source) for _, tick, address in info["stores"]],
        logical_base=1536,
    )
    assert native_after is not None
    native_after, _, checked = reallocate(native_after, offer["logical_scratch_size"], {})
    offer["verified_scratch_reads"] = checked
    offer["physical_load_destination"] = native_after[refill]["load"][offer["refill"][2]][1]
    verify_reference(dict(meta, instrs=native_after), dict(meta, instrs=native))
    native_frames = [bank.trace(native_after, h).protected for h in (7, 8)]
    native_replays = bank.replay_original(native_after)
    print(
        json.dumps(
            {
                "arm": "native",
                **report(native_after),
                "placement": offer,
                "frame": native_frames,
                "replays": native_replays,
            }
        ),
        flush=True,
    )

    oracle = load(bank_tapes / "oracle-889.json.gz")
    info = receipt["conditional"]
    assert digest(oracle) == info["sha256"]
    roots = {r[0]: tuple(sorted(bank.closure.graph.write[r])) for r in bank.closure.replaced}
    grants = {w for words in roots.values() for w in words}
    logical_size = 1536
    target, offers = oracle, []
    for (t, eng, i), refill, dates in info["sites"]:
        _, dest, source = original[t][eng][i]
        addresses = info["offset_registers"]
        candidate, placement = transplant(
            target,
            refill,
            dest,
            addresses[0],
            [(tick, address, source) for tick, address in zip(dates, addresses, strict=True)],
            reserved=grants,
            logical_base=logical_size,
        )
        offers.append(placement)
        if candidate is None:
            print(json.dumps({"arm": "external_r7", "placements": offers}), flush=True)
            return
        target = candidate
        logical_size = max(logical_size, placement["logical_scratch_size"])
    graph = FrozenRegion(target, (), start=0, stop=len(target))
    removed_offsets = []
    for tick, addr in zip(info["offset_clocks"], info["offset_registers"][1:], strict=True):
        [writer] = [r for r in graph.writers[addr] if r[0] == tick]
        if not graph.versions[addr, writer]:
            target[tick]["flow"].pop(writer[2])
            removed_offsets.append(addr)
    target, relocated, checked = reallocate(target, logical_size, roots)
    frames = conditional_frame(bank, target, roots, relocated)
    replays = conditional_replays(bank, target, roots, relocated)
    print(
        json.dumps(
            {
                "arm": "external_r7",
                **report(target),
                "placement": offers,
                "removed_offsets": removed_offsets,
                "frame": frames,
                "replays": replays,
                "verified_scratch_reads": checked,
                "symbolic_memory": conditional_compare(original, oracle, target, roots, relocated, meta),
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bank_checkout", type=Path)
    parser.add_argument("bank_tapes", type=Path)
    args = parser.parse_args()
    study(args.bank_checkout.resolve(), args.bank_tapes)
