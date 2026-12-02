"""Audit and relocate the marginal protected R15 routing of the 861/895 cut."""

import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import random

from scripts.inspect_schedule import slot_effects
from scripts.research.public_d5_d9_cone import PINS
from scripts.research.whole_tape_ownership import EXTERIOR, WOVEN_FILE_SHA, observe, read, site_digest
from upstream.tests import frozen_problem as frozen

SECTIONS = {"prefix012", "prefix34", "wrap11_13", "late14_15"}
# Original address registers and their observed word offsets in both routing epochs.
ADDRESS = {924: 0, 865: 1, 1250: 2, 1415: 4, 97: 6, 877: 7}
RELOAD = {("vload", 375, 924), ("vload", 319, 924)}
ENTRY = 772
SPILL_OFFSET = 42


def scratch_effects(engine, slot):
    if engine == "flow" and slot[0] in ("jump_indirect", "cond_jump", "cond_jump_rel"):
        return [], [(slot[1], 1)]
    return slot_effects(engine, slot)


def selected_trial(row, sections=SECTIONS):
    matches = [(i, trial) for i, trial in enumerate(row["trials"]) if set(trial["sections"]) == sections]
    if len(matches) != 1:
        raise ValueError("expected one matching ownership trial")
    return matches[0]


def validate_ownership(receipt, digest):
    if receipt["schema"] != "sampled-whole-tape-exterior/v1":
        raise ValueError("unknown ownership receipt schema")
    seeds = receipt["seeds"]
    if not seeds or len(seeds) != len(set(seeds)) or {str(seed) for seed in seeds} != receipt["trials"].keys():
        raise ValueError("ownership receipt needs one trial entry per seed")
    if receipt["public_sha256"] != digest:
        raise ValueError("ownership receipt belongs to a different tape")


def selected_membership(row, field, index):
    return {
        tuple(site)
        for group in row["membership"][field]
        if int(group["mask"], 16) & (1 << index)
        for site in group["issues"]
    }


def site_sets(receipt, seed, sections=SECTIONS):
    arms = receipt["trials"][str(seed)]
    result = []
    if arms.keys() != {"7", "8"}:
        raise ValueError("expected both native arms in the ownership receipt")
    for header in ("7", "8"):
        row = arms[header]
        index, trial = selected_trial(row, sections)
        marginal = selected_membership(row, "required_donor", index)
        deep = set(map(tuple, row["public_deep_issues"]))
        if marginal & deep or site_digest(marginal) != trial["donor_additional_sha256"]:
            raise ValueError("marginal ownership mismatch")
        if site_digest(deep) != row["public_deep_sha256"]:
            raise ValueError("deep ownership mismatch")
        result.append((marginal, deep))
    if result[0] != result[1]:
        raise ValueError("native arms disagree on donor membership")
    return result[0]


def native_window(capture, row, sections=SECTIONS):
    """Find native observers of the lease, including preserved exterior slots."""
    index, trial = selected_trial(row, sections)
    released = selected_membership(row, "released_original", index)
    deep = set(map(tuple, row["native_deep_issues"]))
    if site_digest(released) != trial["released_sha256"] or site_digest(deep) != row["native_deep_sha256"]:
        raise ValueError("native ownership mismatch")
    indices = capture["memory"][5]
    window = range(indices + SPILL_OFFSET, indices + SPILL_OFFSET + 12)
    accesses = {
        node[:3]
        for group in ("load_address", "stores")
        for node, (address, *_) in capture[group].items()
        if address in window
    }
    retained = sorted(accesses - released - deep)
    return {
        "full_arm_access_issues": len(accesses),
        "retained_access_issues": len(retained),
        "retained_last_tick": max((site[0] for site in retained), default=None),
        "retained_sites": retained,
    }


def width_cover(addresses, width=8):
    """Minimum number of freely placed contiguous stores to cover these words."""
    starts = []
    for address in sorted(set(addresses)):
        if not starts or address >= starts[-1] + width:
            starts.append(address)
    return starts


def version_lifetimes(capture, sites, *, demand=None):
    """Close each retained memory version at its last pre-bundle observation."""
    indices, values = capture["memory"][5:7]
    reads = defaultdict(list)
    for node, (address, _, _, _, writer, _) in capture["load_address"].items():
        if node[:3] in sites and (demand is None or node in demand):
            if writer is None and values <= address < values + 256:
                reads["initial-values", address, 0].append(node[0])
            elif writer is not None and writer[:3] in sites:
                region = "protected" if address < indices or address >= values + 256 else "input"
                reads[region, writer, writer[0] + 1].append(node[0])
    return {key: max(consumers) for key, consumers in reads.items()}


def live_memory_words(capture, sites, *, demand=None):
    changes = defaultdict(Counter)
    for (region, _, start), end in version_lifetimes(capture, sites, demand=demand).items():
        changes[start][region] += 1
        changes[end + 1][region] -= 1
    live = Counter()
    peak, tick, breakdown = 0, None, {}
    for at, delta in sorted(changes.items()):
        live.update(delta)
        if sum(live.values()) > peak:
            peak, tick = sum(live.values()), at
            breakdown = dict(live)
    return {"peak": peak, "prebundle_tick": tick, "versions": breakdown}


def analyze(capture, marginal, deep):
    selected = marginal | deep
    memory = capture["memory"]
    indices, values = memory[5:7]
    spill = set(range(indices + SPILL_OFFSET, indices + SPILL_OFFSET + 12))
    reads = defaultdict(set)
    for node, (address, _, _, _, writer, _) in capture["load_address"].items():
        reads[writer].add(node)
        if address in spill:
            raise ValueError("relocation overlaps an observed donor load")
    if any(address in spill for address, _, _ in capture["stores"].values()):
        raise ValueError("relocation overlaps an observed donor store")

    effects, audit = {}, {}
    for label, sites in (("marginal", marginal), ("paid_deep", deep)):
        words = {
            node: address
            for node, (address, _, _) in capture["stores"].items()
            if node[:3] in sites and (address < indices or address >= values + 256)
        }
        live = {node for node in words if reads[node]}
        selected_live = {node for node in words if any(read[:3] in selected for read in reads[node])}
        effects[label] = words
        audit[label] = {
            "stores": len({node[:3] for node in words}),
            "word_events": len(words),
            "addresses": sorted(set(words.values())),
            "selected_read_word_events": len(selected_live),
            "all_read_word_events": len(live),
            "donor_exit_word_versions": sum(
                capture["memory_versions"][address] == node for node, address in words.items()
            ),
        }
    marginal_words, deep_words = effects["marginal"], effects["paid_deep"]
    address_sets = [set(words.values()) for words in effects.values()]
    shared = set.intersection(*address_sets)
    audit["shared_protected_addresses"] = sorted(shared)
    audit["protected_union_words"] = len(set.union(*address_sets))
    initial_selected_reads = {
        address
        for node, (address, _, _, _, writer, _) in capture["load_address"].items()
        if node[:3] in selected and writer is None
    }
    audit["protected_union_raw_reads"] = len(set.union(*address_sets) & initial_selected_reads)
    if any(reader[:3] in deep for node in marginal_words for reader in reads[node]):
        raise ValueError("paid deep consumes a marginal protected store")
    for node, address in marginal_words.items():
        op = capture["slots"][node[:3]]
        if ADDRESS.get(op[1], -100) + node[-1] != address or node[0] <= ENTRY:
            raise ValueError("unexpected late-store address")
    reloads = {reader[:3] for node in marginal_words for reader in reads[node]}
    if {capture["slots"][site] for site in reloads} != RELOAD:
        raise ValueError("unexpected reload opcode or consumer")
    for reader, (address, _, _, _, writer, _) in capture["load_address"].items():
        if reader[0] > ENTRY and address in address_sets[0]:
            if reader[:3] not in reloads or writer not in marginal_words:
                raise ValueError("unaccounted late reader of the original frame")
    audit["reload_ticks"] = sorted(site[0] for site in reloads)
    audit["live_marginal_addresses"] = sorted({address for node, address in marginal_words.items() if reads[node]})
    audit["paid_deep_last_protected_store_tick"] = max(node[0] for node in deep_words)
    audit["restore_width8_issue_floor"] = {
        "paid_deep_if_retained_in_place": len(width_cover(deep_words.values())),
        "union_if_retained_in_place": len(width_cover(set.union(*address_sets))),
    }
    audit["direct_input_frame_live_words"] = live_memory_words(capture, selected)
    return audit


def rebase(code, indices, mode="literal"):
    """Patch every table alternative, keeping the original branch targets and slot timing."""
    if code[ENTRY]["flow"] != [["jump_indirect", 800]] or any(code[ENTRY + 1 : ENTRY + 4]):
        raise ValueError("expected the pinned late-dispatch entry and its three empty PCs")
    touched = set()
    for bundle in code[ENTRY:]:
        for engine, slots in bundle.items():
            if engine != "debug":
                for slot in slots:
                    for ports in scratch_effects(engine, slot):
                        for start, width in ports:
                            touched.update(range(start, start + width))
    registers = sorted(set(range(frozen.SCRATCH_SIZE)) - touched)[: len(ADDRESS)]
    if len(registers) != len(ADDRESS):
        raise ValueError("no static dead tail scratch for relocation constants")
    destinations = dict(zip(sorted(ADDRESS), registers, strict=True))
    patched = list(code)
    replacements = Counter()
    for pc in range(ENTRY + 4, len(code)):
        bundle = code[pc]
        loads = [tuple(slot) for slot in bundle.get("load", ())]
        stores = [tuple(slot) for slot in bundle.get("store", ())]
        new_loads = [
            (op, dest, destinations[addr]) if (op, dest, addr) in RELOAD else (op, dest, addr)
            for op, dest, addr in loads
        ]
        new_stores = [(op, destinations.get(addr, addr), value) for op, addr, value in stores]
        if new_loads != loads:
            patched[pc] = bundle | {"load": new_loads}
            replacements["static_loads"] += sum(a != b for a, b in zip(new_loads, loads))
        if new_stores != stores:
            patched[pc] = patched[pc] | {"store": new_stores}
            replacements["static_stores"] += sum(a != b for a, b in zip(new_stores, stores))
    if replacements != {"static_loads": 65, "static_stores": 1024}:
        raise ValueError(f"changed physical case coverage {replacements}")
    setup = [("const", dest, indices + SPILL_OFFSET + ADDRESS[addr]) for addr, dest in destinations.items()]
    patched[ENTRY] = {e: slots for e, slots in code[ENTRY].items() if e != "flow"}
    base = destinations[924]
    offset_alu = [("+", dest, base, addr) for addr, dest in destinations.items() if dest != base]
    if mode == "literal":
        bundles = [{"load": setup[offset : offset + 2]} for offset in range(0, len(setup), 2)]
    elif mode == "base-plus-offset":
        bundles = [
            {"load": [("const", base, indices + SPILL_OFFSET)]},
            {"alu": offset_alu},
        ]
    elif mode == "immediate-base":
        patched[ENTRY]["flow"] = [("add_imm", base, 924, indices + SPILL_OFFSET)]
        bundles = [{"alu": offset_alu}]
    else:
        raise ValueError("unknown relocation address setup")
    for offset, bundle in enumerate(bundles, 1):
        patched[ENTRY + offset] = bundle
    patched[ENTRY + len(bundles)]["flow"] = code[ENTRY]["flow"]
    return patched, dict(replacements, scratch=registers, extra_cycles=len(bundles))


def replay(code, patched, capture, seed, extra_cycles, *, perturb=False, restored=()):
    memory = capture["memory"].copy()
    indices, values = memory[5:7]
    if perturb:
        rng = random.Random(seed)
        memory[indices:values] = [rng.getrandbits(32) for _ in range(values - indices)]
    watched = set(range(indices + SPILL_OFFSET, indices + SPILL_OFFSET + 12))

    class Machine(frozen.Machine):
        def __init__(self, program):
            super().__init__(memory, program, frozen.DebugInfo({}))
            self.enable_debug = self.enable_pause = False
            self.path = []
            self.ports = {}

        def step(self, bundle, core):
            pc = core.pc - 1
            self.path.append(pc)
            for engine, slots in bundle.items():
                for i, slot in enumerate(slots):
                    if engine == "load" and slot[0] != "const":
                        addr = core.scratch[slot[2]]
                        width = 8 if slot[0] == "vload" else 1
                        self.ports[pc, engine, i] = tuple((addr + k, self.mem[addr + k]) for k in range(width))
                    if engine == "store":
                        addr = core.scratch[slot[1]]
                        width = 8 if slot[0] == "vstore" else 1
                        self.ports[pc, engine, i] = tuple((addr + k, core.scratch[slot[2] + k]) for k in range(width))
            super().step(bundle, core)

    base, candidate = Machine(code), Machine(patched)
    base.run()
    candidate.run()
    if candidate.cycle != base.cycle + extra_cycles or base.path != [
        pc for pc in candidate.path if not ENTRY < pc <= ENTRY + extra_cycles
    ]:
        raise ValueError("relocation changed donor control path")
    extra = candidate.ports.keys() - base.ports.keys()
    restored_words = set(restored)
    if not base.ports.keys() <= candidate.ports.keys() or any(engine != "store" for _, engine, _ in extra):
        raise ValueError("unexpected added memory issue")
    written = set()
    for site in extra:
        for address, value in candidate.ports[site]:
            if address not in restored_words or memory[address] != value:
                raise ValueError("unexpected address or value in restore write")
            written.add(address)
    if written != restored_words:
        raise ValueError("missing restore write")
    changed = Counter()
    for site, before in base.ports.items():
        after = candidate.ports[site]
        if before == after:
            if any(address in watched for address, _ in before):
                raise ValueError("unexpected access to the disposable route frame")
            continue
        if any(a >= 12 for a, _ in before) or after != tuple(
            (indices + SPILL_OFFSET + address, payload) for address, payload in before
        ):
            raise ValueError(f"relocation changed memory values or unrelated addresses at {site}")
        changed[site[1]] += 1
    if changed != {"load": 2, "store": 16}:
        raise ValueError(f"unexpected patched path {changed}")
    pending_frame = memory.copy()
    for (pc, engine, _), accesses in candidate.ports.items():
        if engine == "store" and pc <= ENTRY:
            for addr, value in accesses:
                if addr < 12:
                    pending_frame[addr] = value
    if (
        candidate.mem[:12] != pending_frame[:12]
        or any(
            a != b
            for i, (a, b) in enumerate(zip(base.mem, candidate.mem, strict=True))
            if i >= 12 and i not in watched and i not in restored_words
        )
        or any(candidate.mem[address] != memory[address] for address in restored_words)
    ):
        raise ValueError("relocation changed the outside frame")
    if candidate.mem[values : values + 256] != [capture["reference"][15, i, "hashed_val"] for i in range(256)]:
        raise ValueError("relocation changed the reference outputs")
    return {"cycles": candidate.cycle, "relocated_sites": dict(changed)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--woven", type=Path)
    parser.add_argument("--all-six", action="store_true")
    args = parser.parse_args()
    code, digest = read(args.public, PINS[861])
    with gzip.open(args.receipt, "rt") as stream:
        receipt = json.load(stream)
    validate_ownership(receipt, digest)
    seeds = receipt["seeds"]
    native = None
    if args.woven:
        native, _ = read(args.woven, receipt["woven_sha256"], file_sha=WOVEN_FILE_SHA)
    sections = set(EXTERIOR) if args.all_six else SECTIONS
    cases = {}
    for seed in seeds:
        capture = observe(code, 861, seed).capture
        if not cases:
            patches = {
                mode: rebase(code, capture["memory"][5], mode)
                for mode in ("literal", "base-plus-offset", "immediate-base")
            }
        row = analyze(capture, *site_sets(receipt, seed, sections))
        row["replay"] = {
            mode: [
                replay(code, patched, capture, seed, patch["extra_cycles"], perturb=perturb)
                for perturb in (False, True)
            ]
            for mode, (patched, patch) in patches.items()
        }
        if native is not None:
            row["native_window"] = {
                layout: native_window(
                    observe(native, 895, seed, layout).capture, receipt["trials"][str(seed)][str(layout)], sections
                )
                for layout in (7, 8)
            }
        cases[seed] = row
    print(
        json.dumps(
            {
                "public_sha256": digest,
                "sections": sorted(sections),
                "patches": {mode: patch for mode, (_, patch) in patches.items()},
                "cases": cases,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
