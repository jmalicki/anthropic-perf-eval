"""Count which charged arithmetic issues have a known later scratch consumer."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from scripts.research.exterior_startup_dce import BEST, membership
from scripts.research.ssa_slot_cut import work
from scripts.research.whole_tape_ownership import observe, physical, read


def without_successor(ledger, issued, exports=(), *, active_only=False):
    edges = ledger.capture["parents"] if active_only else ledger.parents
    strict = {
        source[:3]
        for dest, parents in edges.items()
        if dest[:3] in issued
        for source in parents
        if source[:3] in issued and source[0] < dest[0]
    }
    strict.update(physical(exports))
    return {site for site in issued - strict if site[1] in {"alu", "valu"}}


def run(donor, woven, cuts, startups, *, r4=None, late_repair=False):
    r4 = {(row["seed"], row["header"]): row for row in r4["rows"]} if r4 else {}
    for seed in cuts["seeds"]:
        donor_observed = observe(donor, 861, seed)
        donor_ports = set().union(*(donor_observed.round_roots[r] for r in range(16) if r != 10))
        donor_ports.update(donor_observed.d10)
        for h in (7, 8):
            arm = cuts["trials"][str(seed)][str(h)]
            startup = startups["trials"][str(seed)][str(h)]
            i = next(i for i, trial in enumerate(arm["trials"]) if trial["sections"] == BEST)
            native_observed = observe(woven, 895, seed, h)
            retired = set(map(tuple, arm["native_deep_issues"]))
            retired.update(membership(arm, "released_original", i))
            retired.update(
                tuple(site)
                for group in startup["membership"]
                if int(group["mask"], 16) >> i & 1
                for site in group["issues"]
            )
            r4_row = r4.get((seed, h), {})
            extra_r4 = {tuple(slot["issue"]) for slot in r4_row.get("retired_issues", ())}
            if r4_row.get("additional_mask_broadcast"):
                extra_r4.add(tuple(r4_row["additional_mask_broadcast"]["retired_issue"]))
            if retired & extra_r4:
                raise ValueError("R4 was charged before the egress refinement")
            native = native_observed.capture["slots"].keys() - retired - extra_r4
            public = set(map(tuple, arm["public_deep_issues"])) | membership(arm, "required_donor", i)
            # Donated instructions being reused here are LOADs whose own
            # operands cannot make an arithmetic slot a last-cycle issue.
            # Conservatively remove the witnessed loans before checking RAW.
            public -= {tuple(row["donor"]) for row in arm["trials"][i]["same_original_tree_vectors"]}
            if h == 7:
                origins = {origin: set() for origin in (31, 63, 127)}
                donor_base = donor_observed.capture["memory"][4]
                for word, (address, _, opc, lane, _, proper) in donor_observed.capture["load_address"].items():
                    if word[:3] in public and proper and opc == "vload":
                        origin = address - donor_base - lane
                        if origin in origins:
                            origins[origin].add(word[:3])
                if any(len(value) != 1 for value in origins.values()):
                    raise ValueError("missing uniquely identified paid deep input loans")
                public -= set().union(*origins.values())
            kept_adapter_inputs = set(map(tuple, startup["held_adapter_producers"]))
            bridged = {node for node in native_observed.parents if node[:3] in kept_adapter_inputs}
            public_operands = {
                p for node, parents in donor_observed.parents.items() if node[:3] in public for p in parents
            }
            for cell, tails in donor_observed.capture["tails"].items():
                if tails & public_operands:
                    # For D8/D9 the new restoration is a strict later user of
                    # the native lazy tail. Elsewhere the port's priced donor
                    # reader consumes the common native tail directly.
                    matched = native_observed.capture["tails"][cell] & native_observed.hashes
                    if len(matched) != 1:
                        raise ValueError("the native hash has an ambiguous tail port")
                    bridged.update(matched)
            uncertain_native = without_successor(native_observed, native, bridged)
            uncertain_donor = without_successor(donor_observed, public, donor_ports)
            inactive_donor = without_successor(donor_observed, public, donor_ports, active_only=True)
            uncertain = work(uncertain_native)["arith"] + work(uncertain_donor)["arith"]
            # All 512 adapter operations produce words for a separate
            # parity, address or mix use. Give the full unbound fourteen
            # literal changes free terminal issue capacity.
            available = min(60, uncertain + 14)
            # The late repair's additional ALU words feed a separate
            # restore store under the verified frame-repair contract.
            frame_cost = 5 if late_repair else 0
            arithmetic = work(native)["arith"] + work(public)["arith"] + 512 + 14 + frame_cost
            slack = startup["trials"][i]["remaining"]["arith"] + work(extra_r4)["arith"] - frame_cost
            if slack != 51600 - arithmetic:
                raise ValueError("strict successor census and startup price disagree")
            yield {
                "seed": seed,
                "header": h,
                "priced_arithmetic": arithmetic,
                "native_without_known_successor": work(uncertain_native)["arith"],
                "donor_without_known_successor": work(uncertain_donor)["arith"],
                "donor_without_known_active_successor": work(inactive_donor)["arith"],
                "active_only_last_bundle_idle": max(
                    0, 60 - work(uncertain_native)["arith"] - work(inactive_donor)["arith"] - 14
                ),
                "unbound_literal_arithmetic": 14,
                "late_frame_arithmetic": frame_cost,
                "max_last_bundle_arithmetic": available,
                "minimum_last_bundle_idle": 60 - available,
                "slack_after_last_bundle": slack - (60 - available),
                "shortfall_at_860": max(0, 60 - available - slack),
                "native_unclassified_issues": sorted(uncertain_native),
                "donor_unclassified_issues": sorted(uncertain_donor),
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("public", "woven", "ownership", "startup"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--r4", type=Path)
    parser.add_argument("--late-repair", action="store_true")
    args = parser.parse_args()
    donor, donor_sha = read(args.public)
    woven, woven_sha = read(args.woven)
    with gzip.open(args.ownership, "rt") as stream:
        cuts = json.load(stream)
    with gzip.open(args.startup, "rt") as stream:
        startup = json.load(stream)
    if (donor_sha, woven_sha) != (cuts["public_sha256"], cuts["woven_sha256"]):
        raise ValueError("endpoint uses a different tape than the issue counts")
    r4 = None
    if args.r4:
        r4 = json.loads(gzip.decompress(args.r4.read_bytes()))
        if (
            r4["ownership_sha256"] != hashlib.sha256(args.ownership.read_bytes()).hexdigest()
            or r4["startup_sha256"] != hashlib.sha256(args.startup.read_bytes()).hexdigest()
        ):
            raise ValueError("R4 receipt names a different paid trial")
    print(json.dumps(list(run(donor, woven, cuts, startup, r4=r4, late_repair=args.late_repair)), indent=2))


if __name__ == "__main__":
    main()
