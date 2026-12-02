"""Trace semantic hash constant providers and price exclusive issue substitutions."""

import argparse
from collections import Counter, defaultdict
from functools import cache
import gzip
import json
from pathlib import Path

from scripts.research.exterior_startup_dce import BEST, membership
from scripts.research.public_d5_d9_cone import PINS, closure
from scripts.research.ssa_slot_cut import work
from scripts.research.whole_tape_ownership import observe, physical, read
from verification.kernel_dataflow import MASK, _FOLD


def constants(ledger, header_override=None, ports=None):
    capture = ledger.capture

    @cache
    def evaluate(token):
        if token is None:
            return 0
        if ports and token in ports:
            return ports[token]
        if not capture["geometry_only"][token]:
            return None
        engine = token[1]
        instruction = capture["slots"][token[:3]]
        opcode = instruction[0]
        if engine == "load":
            if opcode == "const":
                return instruction[2] % MASK
            address, _, _, _, stored, fixed = capture["load_address"][token]
            if fixed and stored is None and address < capture["memory"][4]:
                if header_override is None:
                    return capture["memory"][address]
                shape_addr = evaluate(capture["operand_versions"][token][0])
                if shape_addr is not None and opcode == "vload":
                    shape_addr += token[3]
                if shape_addr == address:
                    return header_override[address]
                return None
            return None
        if token not in capture["operand_versions"]:
            return None
        args = tuple(evaluate(p) for p in capture["operand_versions"][token])
        if opcode in ("select", "vselect"):
            cond, yes, no = args
            if cond is None:
                return yes if yes == no else None
            return yes if cond else no
        if any(value is None for value in args):
            return None
        if opcode in {"/", "//", "%", "cdiv"} and args[1] == 0:
            return None
        if opcode in {"<<", ">>"} and args[1] >= 32:
            return 0
        if opcode in _FOLD:
            return _FOLD[opcode](*args) % MASK
        if opcode == "multiply_add":
            a, b, c = args
            return (a * b + c) % MASK
        if opcode == "add_imm":
            return (args[0] + instruction[3]) % MASK
        if opcode == "vbroadcast":
            return args[0]
        return None

    return evaluate


def providers(ledger, scope):
    """Collect exact u32 constant operand versions in the matched hash body."""
    evaluate = constants(ledger)
    edges = set()
    pattern = defaultdict(list)
    buyers = set(ledger.hashes)
    buyers.update(set().union(*ledger.corrections.values()))
    for consumer in sorted(buyers):
        labels = {name for name, _, _ in ledger.capture["signatures"][consumer]}
        if scope == "middle" and not labels & {"merged FMA 33", "merged FMA 16896"}:
            continue
        inputs = ledger.capture["operand_versions"][consumer]
        known = [(p, v) for p in inputs if p is not None and (v := evaluate(p)) is not None]
        if scope == "middle":
            coefficient, bias = (33, 0xE9F8CC1D) if "merged FMA 33" in labels else (16896, 0xACCF6200)
            if sorted(v for _, v in known) != sorted((coefficient, bias)):
                raise ValueError("an affine operand was not a proven constant")
            pattern[consumer[:3]].append(coefficient)
        for producer, value in known:
            edges.add((producer, consumer))
    # The constant evaluator has discharged the predicate on a selected
    # lane. Following its inactive arm would charge an unrelated data value.
    cone = closure(ledger.capture["parents"], {p for p, _ in edges}, set())
    if any(evaluate(p) is None for p in cone):
        raise ValueError("an affine constant depends on an unproved word")
    return edges, cone, Counter(tuple(v) for v in pattern.values())


def standalone(ledger, scope):
    edges, cone, pattern = providers(ledger, scope)
    return {
        "operand_versions": len({p for p, _ in edges}),
        "consumer_word_edges": len(edges),
        "gross": work(physical(cone)),
        "pool": {str(key): count for key, count in pattern.items()},
    }


def private_native(ledger, edges, cone, excluded, reserved):
    eligible = physical(cone) - excluded - reserved
    users = defaultdict(set)
    for dest, ps in ledger.parents.items():
        for source in ps:
            if (source, dest) not in edges:
                users[source[:3]].add(dest[:3])
    while True:
        outside = {site for site in eligible if users[site] - eligible - excluded}
        if not outside:
            return eligible
        eligible -= outside


def analyze(public, woven, uniform, cuts, startup, seeds):
    rows = []
    for seed in seeds:
        donor = observe(public, 861, seed, operand_words=True)
        donor_uses, donor_cone, donor_pattern = providers(donor, "middle")
        for h in (7, 8):
            arm = cuts["trials"][str(seed)][str(h)]
            dce = startup["trials"][str(seed)][str(h)]
            i = next(i for i, trial in enumerate(arm["trials"]) if trial["sections"] == BEST)
            retired = set(map(tuple, arm["native_deep_issues"])) | membership(arm, "released_original", i)
            retired.update(
                tuple(site) for row in dce["membership"] if int(row["mask"], 16) >> i & 1 for site in row["issues"]
            )
            held = set().union(
                *(
                    set(map(tuple, dce[k]))
                    for k in (
                        "literal_binding_reservations",
                        "held_adapter_producers",
                        "held_control",
                        "held_deep_raw_sources",
                    )
                )
            )
            held.update(map(tuple, dce["raw"][i]["held_shallow_sources"]))
            priced_donor = set(map(tuple, arm["public_deep_issues"])) | membership(arm, "required_donor", i)
            target = observe(woven, 895, seed, h, operand_words=True)
            linear = observe(uniform, 895, seed, h, operand_words=True)
            native_uses, native_cone, _ = providers(target, "middle")
            native_private = private_native(target, native_uses, native_cone, retired, held)
            donor_add = physical(donor_cone) - priced_donor
            evaluate = constants(donor)
            alternate = constants(donor, (16, 2047, 256, 10, 8, 2055, 2311, 2567))
            donor_const = {evaluate(p) for p, _ in donor_uses if p[:3] in priced_donor}
            mismatched = {p: (evaluate(p), alternate(p)) for p, _ in donor_uses if evaluate(p) != alternate(p)}
            header_words = sorted(
                {
                    row[0]
                    for p, row in donor.capture["load_address"].items()
                    if p in donor_cone and row[5] and row[0] < donor.capture["memory"][4]
                }
            )
            seed33 = {p for p, (a, b) in mismatched.items() if a == 33 and b == 28 and p[1] == "alu"}
            native33 = {
                p
                for p in native_private
                if target.capture["slots"][p][0] == "const" and target.capture["slots"][p][2] == 33
            }
            normalized = constants(donor, (16, 2047, 256, 10, 8, 2055, 2311, 2567), {p: 33 for p in seed33})
            normalized_ok = len(seed33) == len(native33) == 1 and all(
                normalized(p) == evaluate(p) for p, _ in donor_uses
            )
            row = {
                "seed": seed,
                "header": h,
                "uniform": standalone(linear, "middle"),
                "woven": standalone(target, "middle"),
                "donor": standalone(donor, "middle"),
                "native_exclusive_issue_credit": work(native_private),
                "already_priced_donor_producers": work(physical(donor_cone) & priced_donor),
                "already_priced_coefficient_word_values": sorted(donor_const),
                "donor_added": work(donor_add),
                "donor_original_header_words": header_words,
                "mismatched_if_using_native_eight_word_header": [
                    {"writer": p, "frozen7": a, "native8": b} for p, (a, b) in sorted(mismatched.items())
                ],
                "constant33_only_rebind": {
                    "proves_all_eight_word_coefficient_outputs": normalized_ok,
                    "donor_input_versions": sorted(seed33),
                    "keep_native_literal_sites": sorted(native33),
                    "net_credit": {
                        key: work(native_private - native33)[key] - work(donor_add)[key] for key in work(donor_add)
                    }
                    if normalized_ok
                    else None,
                },
                "native_credit_sites": sorted(native_private),
                "donor_added_sites": sorted(donor_add),
            }
            rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("public", "woven", "uniform", "ownership", "startup"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--seeds", nargs="+", type=int, default=[1, 7])
    args = parser.parse_args()
    public, _ = read(args.public, PINS[861])
    woven, native_sha = read(args.woven)
    uniform, _ = read(args.uniform)
    with gzip.open(args.ownership, "rt") as stream:
        cuts = json.load(stream)
    with gzip.open(args.startup, "rt") as stream:
        startup = json.load(stream)
    if native_sha != cuts["woven_sha256"]:
        raise ValueError("hash-setup screen needs the pinned woven arm")
    print(json.dumps(analyze(public, woven, uniform, cuts, startup, args.seeds), indent=2))


if __name__ == "__main__":
    main()
