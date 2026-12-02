"""Cross-origin structural identity audit for the charged all-six splice."""

import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import random

from scripts.inspect_schedule import slot_effects
from scripts.research.public_d5_d9_cone import PINS, trace
from scripts.research.whole_tape_ownership import read, site_digest
from upstream.tests import frozen_problem as frozen
from verification.kernel_dataflow import Terms


def members(groups):
    return {tuple(site) for row in groups if int(row["mask"], 16) & (1 << 62) for site in row["issues"]}


def site_key(capture, site):
    tick, engine, index = site
    return capture["pcs"][tick], engine, index


def effects(engine, slot):
    writes, reads = slot_effects(engine, slot)
    if engine == "flow" and slot[0] in {"cond_jump", "cond_jump_rel", "jump_indirect", "trace_write"}:
        reads = [(slot[1], 1)]
    return writes, reads


def symbols(capture, origin, ports, terms):
    """Rebuild exact word operands; treat unproved memory versions as private."""
    registers = {}
    by_issue = {}
    consumers = defaultdict(set)
    initial = capture["memory"]
    for tick, bundle in group_ticks(capture["slots"]):
        updates = {}
        for (_, engine, index), slot in bundle:
            site = tick, engine, index
            opcode = slot[0]
            writes, reads = effects(engine, slot)
            vectors = []
            if not writes:
                for base, width in reads:
                    for addr in range(base, base + width):
                        if addr in registers:
                            consumers[registers[addr][0]].add(site)
                continue
            for base, width in writes:
                for lane in range(width):
                    token = (*site, lane)
                    arguments = []
                    for address, size in reads:
                        source = registers.get(address + (lane if size > 1 else 0))
                        if source is not None:
                            consumers[source[0]].add(site)
                        arguments.append(terms.const(0) if source is None else source[1])
                    if token in ports:
                        term = terms._intern(("port", *ports[token]))
                    elif opcode == "const":
                        term = terms.const(slot[2])
                    elif opcode == "vbroadcast":
                        term = arguments[0]
                    elif opcode == "add_imm":
                        term = terms.binop("+", arguments[0], terms.const(slot[3]))
                    elif opcode == "multiply_add":
                        term = terms.binop("+", terms.binop("*", *arguments[:2]), arguments[2])
                    elif opcode in ("select", "vselect"):
                        p, a, b = arguments
                        constant = terms.const_value(p)
                        term = (a if constant else b) if constant is not None else terms.select(p, a, b)
                    elif engine in ("alu", "valu"):
                        term = terms.binop(opcode, *arguments)
                    elif engine == "load":
                        address, _, _, offset, _, fixed = capture["load_address"][token]
                        pointer = terms.const_value(arguments[0])
                        if fixed and pointer is not None and pointer + offset == address:
                            term = initial_term(terms, initial, address, origin)
                        else:
                            term = terms._intern(("private", origin, *site, lane))
                    else:
                        raise ValueError(f"unsupported writing issue {slot}")
                    vectors.append(term)
                    updates[base + lane] = token, term
            by_issue[site] = tuple(vectors)
        registers.update(updates)
    return by_issue, consumers


def initial_term(terms, memory, address, origin):
    if address < memory[4]:
        return terms.const(memory[address])
    if address < memory[5]:
        return terms._intern(("tree", address - memory[4]))
    if memory[6] <= address < memory[6] + memory[2]:
        return terms._intern(("Values", address - memory[6]))
    return terms._intern(("other-entry-memory", origin, address))


def group_ticks(slots):
    bundles = defaultdict(list)
    for site, slot in slots.items():
        bundles[site[0]].append((site, slot))
    return sorted(bundles.items())


def audit(public, native, seed, header, owned, startup):
    captures = [{}, {}]
    trace(public, 861, seed, capture=captures[0], ledger_only=True)
    trace(native, 895, seed, capture=captures[1], ledger_only=True, layout=header)
    for prefix, capture in zip(("public", "native"), captures):
        if capture["pcs"] != {int(k): v for k, v in owned[f"{prefix}_pc_by_tick"].items()}:
            raise ValueError("trace path differs from the ownership receipt")
    membership = owned["membership"]
    released = members(membership["released_original"])
    extra_donor = members(membership["required_donor"])
    selected_dce = members(startup["membership"])
    row = owned["trials"][62]
    if site_digest(released) != row["released_sha256"] or site_digest(extra_donor) != row["donor_additional_sha256"]:
        raise ValueError("selection differs from the charged receipt")
    shared_loads = {tuple(pair["donor"]) for pair in row["same_original_tree_vectors"]}
    donor_set = extra_donor | set(map(tuple, owned["public_deep_issues"]))
    bank = set(map(tuple, startup["held_deep_raw_sources"]))
    if bank:
        by_address = {}
        for site in bank:
            cap = captures[1]
            start = cap["memory"][4]
            by_address[tuple(cap["load_address"][(*site, lane)][0] - start for lane in range(8))] = site
        cap = captures[0]
        for site in donor_set:
            if cap["slots"][site][0] != "vload":
                continue
            start = cap["memory"][4]
            footprint = [cap["load_address"][(*site, lane)] for lane in range(8)]
            if all(row[5] for row in footprint) and tuple(row[0] - start for row in footprint) in by_address:
                shared_loads.add(site)
    donor_set -= shared_loads
    native_set = set(captures[1]["slots"]) - released - selected_dce - set(map(tuple, owned["native_deep_issues"]))
    reserved = set(map(tuple, startup["literal_binding_reservations"]))
    terms = Terms()
    donor_ports, native_ports = (
        {tuple(row[side]): (row["round"], row["item"]) for row in owned["prehash_ports"]}
        for side in ("donor", "native")
    )
    donor_nodes, donor_consumers = symbols(captures[0], "donor", donor_ports, terms)
    native_nodes, native_consumers = symbols(captures[1], "native", native_ports, terms)
    index = defaultdict(set)
    for source in native_set - reserved:
        if source in native_nodes and source[1] in ("alu", "valu", "load", "flow"):
            index[native_nodes[source]].add(source)
    matches = {}
    for sink in sorted(donor_set):
        if sink not in donor_nodes or not index[donor_nodes[sink]]:
            continue
        if any((*sink, i) in donor_ports for i in range(len(donor_nodes[sink]))):
            continue
        uses = set().union(*(donor_consumers[(*sink, i)] for i in range(len(donor_nodes[sink])))) & donor_set
        if not uses:
            continue
        matches[site_key(captures[0], sink)] = {
            "sources": {site_key(captures[1], src) for src in index[donor_nodes[sink]]},
            "donor_uses": {site_key(captures[0], use) for use in uses},
            "constant": [terms.const_value(t) for t in donor_nodes[sink]],
            "donor_op": captures[0]["slots"][sink][0],
            "donor_use_interval": [min(use[0] for use in uses), max(use[0] for use in uses)],
            "native_sources": {
                site_key(captures[1], src): source_lifetime(captures[1], src, native_consumers, native_set)
                for src in index[donor_nodes[sink]]
            },
        }
    return matches


def source_lifetime(capture, source, consumers, kept):
    writes, _ = effects(source[1], capture["slots"][source])
    ((base, width),) = writes
    uses = {site[0] for lane in range(width) for site in consumers[(*source, lane)] & kept}
    overwrite = min(
        (
            site[0]
            for site, slot in capture["slots"].items()
            if site in kept
            and site[0] > source[0]
            and any(addr < base + width and base < addr + size for addr, size in effects(site[1], slot)[0])
        ),
        default=None,
    )
    return {
        "base": base,
        "def_tick": source[0],
        "last_native_read": max(uses, default=None),
        "first_retained_overwrite": overwrite,
    }


def static_bank(code, site):
    """Certify the shape of an invariant single-definition scratch bank."""
    pc, engine, index = site
    ((base, width),) = effects(engine, code[pc][engine][index])[0]
    window = set(range(base, base + width))
    writers, split = [], []
    readers = 0
    for tick, bundle in enumerate(code):
        for mode, slots in bundle.items():
            for idx, slot in enumerate(slots):
                writes, reads = effects(mode, slot)
                for address, size in writes:
                    if window.intersection(range(address, address + size)):
                        writers.append((tick, mode, idx))
                for address, size in reads:
                    span = set(range(address, address + size))
                    if window & span:
                        readers += 1
                        if span - window:
                            split.append((tick, mode, idx, address, size))
    return {"base": base, "width": width, "writers": writers, "operand_spans": readers, "split_operand_spans": split}


def machine(image, code):
    result = frozen.Machine(image, code, frozen.DebugInfo({}))
    result.enable_debug = result.enable_pause = False
    return result


def verify_19(public, native, seeds):
    """Replay the paid native producer in the donor's physical bank.

    The frozen projection fixes donor placement and inputs the native scalar
    literal in an otherwise untouched word. It does not allocate a two-origin
    full tape. The source operation issues exactly where the donor FMA issued.
    """
    donor_site = 3, "valu", 2
    bank = static_bank(public, donor_site)
    if bank["writers"] != [donor_site] or bank["split_operand_spans"] or bank["width"] != frozen.VLEN:
        raise ValueError("selected donor bank is not an isolated vector operand")
    literal = native[2]["load"][1]
    broadcast = native[3]["valu"][1]
    if literal != ["const", 26, 19] or broadcast != ["vbroadcast", 41, 26]:
        raise ValueError("native paid carrier has changed")
    touched = {
        word
        for bundle in public
        for engine, slots in bundle.items()
        for slot in slots
        for group in effects(engine, slot)
        for base, size in group
        for word in range(base, base + size)
    }
    (spare,) = set(range(frozen.SCRATCH_SIZE)) - touched
    patched = list(public)
    patched[3] = dict(public[3])
    patched[3]["valu"] = list(public[3]["valu"])
    patched[3]["valu"][2] = [broadcast[0], bank["base"], spare]
    for seed in seeds:
        rng = random.Random(seed)
        tree = frozen.Tree(10, [rng.getrandbits(32) for _ in range(2047)])
        data = frozen.Input([0] * 256, [rng.getrandbits(32) for _ in range(256)], 16)
        image = frozen.build_mem_image(tree, data)
        control = machine(image, public)
        projected = machine(image, patched)
        projected.cores[0].scratch[spare] = literal[2]
        control.run()
        projected.run()
        projected.cores[0].scratch[spare] = 0
        if (
            control.cycle != 861
            or projected.cycle != control.cycle
            or control.mem != projected.mem
            or projected.cores[0].scratch != control.cores[0].scratch
        ):
            raise ValueError(f"frozen projection differs on seed {seed}")
    return {
        "source": [3, "valu", 1],
        "paid_literal": [2, "load", 1],
        "donor_fma": donor_site,
        "bank": bank,
        "projection_scalar": spare,
        "frozen_replay_count": len(seeds),
        "projected_cycles": 861,
    }


def verify_reduced_19(public, native, cases):
    """Keep one physically encoded reader of each origin and coallocate their bank."""
    load = native[2]["load"][1]
    source = native[3]["valu"][1]
    reload_input = native[3]["load"][0]
    native_use = native[7]["valu"][3]
    donor_use = public[732]["flow"][0]
    duplicate = public[3]["valu"][2]
    if native_use != [">>", 129, 25, 41] or donor_use != ["vselect", 120, 272, 650, 1407]:
        raise ValueError("reduced native/donor use has changed")
    if duplicate != ["multiply_add", 1407, 1250, 1416, 865]:
        raise ValueError("reduced donor constant definition has changed")
    merged_use = donor_use[:-1] + [source[1]]
    separate = [
        {"load": [load]},
        {"valu": [source, duplicate], "load": [reload_input]},
        {"valu": [native_use], "flow": [donor_use]},
    ]
    merged = [
        {"load": [load]},
        {"valu": [source], "load": [reload_input]},
        {"valu": [native_use], "flow": [merged_use]},
    ]
    for case in range(cases):
        rng = random.Random(case)
        entry = [0] * frozen.SCRATCH_SIZE
        input_words = [rng.getrandbits(32) for _ in range(8)]
        entry[650:658] = [rng.getrandbits(32) for _ in range(8)]
        entry[272:280] = [rng.getrandbits(32) if lane % 2 else 0 for lane in range(8)]
        for base, value in ((1250, 2), (1416, 9), (865, 1)):
            entry[base : base + 8] = [value] * 8
        expected = {
            120: [value if flag else 19 for flag, value in zip(entry[272:280], entry[650:658])],
            129: [value >> 19 for value in input_words],
        }
        for tape in (separate, merged):
            runner = machine(input_words, tape)
            runner.cores[0].scratch[:] = entry
            runner.run()
            if runner.cycle != 3 or any(
                runner.cores[0].scratch[addr : addr + 8] != value for addr, value in expected.items()
            ):
                raise ValueError(f"reduced coallocation replay differs on case {case}")
    return {
        "cases": cases,
        "cycles_each": 3,
        "separate_valu": 3,
        "merged_valu": 2,
        "additional_moves": 0,
        "shared_base": 41,
        "native_use": [7, "valu", 3],
        "donor_use": [732, "flow", 0],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path)
    parser.add_argument("receipts", type=Path)
    parser.add_argument("--seeds", type=int, nargs="+")
    parser.add_argument("--verify-19", type=int, default=0, metavar="CASES")
    args = parser.parse_args()
    owned, startup = (
        json.load(gzip.open(args.receipts / name, "rt"))
        for name in ("whole-tape-stage1-nine.json.gz", "exterior-startup-stage1.json.gz")
    )
    public, _ = read(args.public, PINS[861])
    native, _ = read(args.receipts / "woven-native.kernel.json", owned["woven_sha256"])
    output = {}
    for header in (7, 8):
        common = None
        paths = args.seeds or owned["seeds"]
        per_seed = {}
        ones_and_19 = {}
        for seed in paths:
            matches = audit(
                public,
                native,
                seed,
                header,
                owned["trials"][str(seed)][str(header)],
                startup["trials"][str(seed)][str(header)],
            )
            per_seed[seed] = dict(Counter(k[1] for k in matches))
            ones_and_19[seed] = {
                str(row["constant"][0]): {
                    "donor_use_interval": row["donor_use_interval"],
                    "native_sources": [{"site": src, **life} for src, life in row["native_sources"].items()],
                }
                for site, row in matches.items()
                if site in {(0, "valu", 0), (3, "valu", 2)}
            }
            if common is None:
                common = matches
                continue
            common = {
                site: {
                    **row,
                    "sources": row["sources"] & matches[site]["sources"],
                    "donor_uses": row["donor_uses"] | matches[site]["donor_uses"],
                }
                for site, row in common.items()
                if site in matches and row["sources"] & matches[site]["sources"]
            }
        output[header] = {
            "per_seed": per_seed,
            "intervals": ones_and_19,
            "common": [
                {
                    "donor": site,
                    "donor_op": row["donor_op"],
                    "constant": row["constant"],
                    "sources": sorted(row["sources"]),
                    "donor_uses": sorted(row["donor_uses"]),
                }
                for site, row in sorted(common.items())
            ],
        }
    output["vector_banks"] = {
        str(base): static_bank(public, site)
        for base, site in (
            (865, (0, "valu", 0)),
            (1343, (1, "valu", 0)),
            (1416, (2, "valu", 1)),
            (1407, (3, "valu", 2)),
        )
    }
    if args.verify_19:
        output["projection_19"] = verify_19(public, native, range(50000, 50000 + args.verify_19))
        output["reduced_19"] = verify_reduced_19(public, native, args.verify_19)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
