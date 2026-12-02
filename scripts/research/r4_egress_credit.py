"""Check whether the joined public prefix already supplies the R4-to-D5 edge."""

import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path

from upstream.tests.frozen_problem import HASH_STAGES
from scripts.research.common_hash_setup import constants
from scripts.research.exterior_startup_dce import BEST, bound_native_arms, join_native_parents, membership
from scripts.research.ssa_slot_cut import work
from scripts.research.whole_tape_ownership import deep_entry, observe, physical, read


def setup_sites(startup, index):
    return {
        tuple(site)
        for group in startup["membership"]
        if int(group["mask"], 16) >> index & 1
        for site in group["issues"]
    }


def proof(public, woven, ownership, startup, arms, recipes):
    bindings = {}
    for h, (_, graph, mapped) in bound_native_arms(arms, recipes, woven).items():
        source = {
            site
            for site in graph.slots
            if (region := graph.region(site)).get("round") == 4 and region.get("kind") == "index_step"
        }
        by_site = {mapped[site]: graph.owner[site] for site in source}
        if any(graph.slots[site][0] != "&" for site in source) or work(by_site)["arith"] != 256:
            raise ValueError("expected 256 lanes of R4 parity")
        raw_users = {consumer for predecessor, consumer in graph.scratch if predecessor in source}
        if raw_users - mapped.keys():
            raise ValueError("R4 bit escapes into an unmapped native consumer")
        if len(raw_users) != 32 or any(
            graph.region(site).get("round") != 5
            or graph.region(site).get("kind") != "tree_access:gather"
            or graph.slots[site][0] != "multiply_add"
            for site in raw_users
        ):
            raise ValueError("the old R4 bit has a non-address reader")
        bindings[h] = graph, mapped, by_site, {mapped[site] for site in raw_users}

    if not HASH_STAGES[-1][1] & 1:
        raise ValueError("expected the final lazy hash XOR to invert parity")
    for seed in ownership["seeds"]:
        donor = observe(public, 861, seed, operand_words=True)
        evaluate = constants(donor)
        for header, (graph, mapped, by_site, static_users) in bindings.items():
            arm = ownership["trials"][str(seed)][str(header)]
            dce = startup["trials"][str(seed)][str(header)]
            index = next(i for i, row in enumerate(arm["trials"]) if row["sections"] == BEST)
            old_deep = set(map(tuple, arm["native_deep_issues"]))
            old_exterior = membership(arm, "released_original", index)
            old_setup = setup_sites(dce, index)
            removed = old_deep | old_exterior | old_setup
            r4 = set(by_site)
            if r4 & removed:
                raise ValueError("R4 parity was already credited")
            original = observe(woven, 895, seed, header)
            parents = join_native_parents(original, graph, mapped)
            users = {reader for reader, ps in parents.items() if ps & r4}
            if (users | static_users) - removed:
                raise ValueError(f"R4 predicate has an outside reader: {(users | static_users) - removed}")
            exact_bits = {
                item: token
                for token, (name, r, item) in original.capture["branch_bits"].items()
                if r == 4 and name == "branch lazy bit" and token[:3] in r4
            }
            if len(exact_bits) != 256 or physical(exact_bits.values()) != r4:
                raise ValueError("native old predicate identities changed")

            charged_deep = set(map(tuple, arm["public_deep_issues"]))
            charged = charged_deep | membership(arm, "required_donor", index)
            entry = deep_entry(donor, charged_deep)
            if physical(entry) - charged:
                raise ValueError("a joined D5 entry word is still borrowed from the native prefix")
            signed = {
                item: token
                for token, (name, r, item) in donor.capture["branch_bits"].items()
                if r == 4 and name == "branch negative offset" and token[:3] in charged
            }
            if set(signed) != set(exact_bits):
                raise ValueError("donor did not already pay for all R4 branch versions")
            all_public_bits = {
                token: name
                for token, (name, r, _) in donor.capture["branch_bits"].items()
                if r == 4 and token[:3] in charged
            }
            if set(all_public_bits.values()) != {"branch negative offset"}:
                raise ValueError("unexpected charged true or lazy binary offset at donor R4")
            consumers = defaultdict(list)
            for dst, ps in donor.parents.items():
                if dst[:3] not in charged:
                    continue
                for src in set(ps) & all_public_bits.keys():
                    consumers[src].append(dst)

            detail = []
            first_dispatch = min(key[0] for key in donor.capture["targets"])
            for item, output in sorted(signed.items()):
                (raw,) = original.capture["tails"][4, item] & original.hashes
                (donor_raw,) = donor.capture["tails"][4, item] & donor.hashes
                live = sorted(consumers[output])
                if donor_raw not in donor.parents[output] or raw not in original.parents[exact_bits[item]]:
                    raise ValueError("the offset does not come from the expected full lazy state")
                (mask,) = set(donor.parents[output]) - {donor_raw}
                if donor.capture["slots"][output[:3]][0] != "|" or evaluate(mask) != 0xFFFFFFFE:
                    raise ValueError("the donor does not emit the signed lazy-state offset")
                if not live or any(not output[0] < use[0] < first_dispatch for use in live):
                    raise ValueError("a signed offset lacks a strict pre-dispatch paid reader")
                detail.append(
                    {
                        "item": item,
                        "native_full_lazy_state": raw,
                        "native_retired_binary_bit": exact_bits[item],
                        "donor_full_lazy_state_port": donor_raw,
                        "donor_paid_signed_offset": output,
                        "donor_offset_pc": donor.capture["pcs"][output[0]],
                        "offset_mask_producer": mask,
                        "paid_donor_consumers": live,
                        "minimum_observed_donor_offset_to_reader_gap": min(use[0] - output[0] for use in live),
                    }
                )
            (mask_setup,) = {
                p for issue in r4 for p in parents[issue] if original.capture["slots"][p][0] == "vbroadcast"
            }
            mask_users = {reader for reader, ps in parents.items() if mask_setup in ps}
            keep = set(map(tuple, dce["literal_binding_reservations"]))
            keep.update(map(tuple, dce["held_adapter_producers"]))
            keep.update(map(tuple, dce["held_control"]))
            keep.update(map(tuple, dce["held_deep_raw_sources"]))
            keep.update(map(tuple, dce["raw"][index]["held_shallow_sources"]))
            if mask_setup in removed | keep or mask_users - removed - r4:
                raise ValueError("the R4 mask broadcast is still retained elsewhere")
            (mask_source,) = parents[mask_setup]
            if mask_source not in keep:
                raise ValueError("reserve the independently credited scalar literal")
            credit = work(r4)
            including_mask = work(r4 | {mask_setup})
            previous = dce["trials"][index]["remaining"]
            yield {
                "seed": seed,
                "header": header,
                "selection": BEST,
                "native_only_credit": credit,
                "remaining_before_frame_and_calendar": {key: value + credit[key] for key, value in previous.items()},
                "native_credit_including_mask": including_mask,
                "remaining_including_mask": {key: value + including_mask[key] for key, value in previous.items()},
                "retired_issues": [{"issue": site, "ssa": by_site[site]} for site in sorted(r4)],
                "additional_mask_broadcast": {
                    "retired_issue": mask_setup,
                    "all_readers": sorted(mask_users),
                    "reserved_scalar_source": mask_source,
                    "work": work({mask_setup}),
                },
                "native_old_readers_all_retired": sorted(users | static_users),
                "known_replaced_deep_entries": sorted(entry),
                "operand_ports": detail,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("public", "woven", "ownership", "startup"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--arms", required=True, type=Path)
    parser.add_argument("--recipes", required=True, type=Path)
    args = parser.parse_args()
    donor, donor_sha = read(args.public)
    woven, woven_sha = read(args.woven)
    with gzip.open(args.ownership, "rt") as stream:
        ownership = json.load(stream)
    with gzip.open(args.startup, "rt") as stream:
        startup = json.load(stream)
    if (donor_sha, woven_sha) != (ownership["public_sha256"], ownership["woven_sha256"]):
        raise ValueError("R4 proof needs the exact ownership tapes")
    report = {
        "schema": "r4-egress-provider/v1",
        "ownership_sha256": hashlib.sha256(args.ownership.read_bytes()).hexdigest(),
        "startup_sha256": hashlib.sha256(args.startup.read_bytes()).hexdigest(),
        "rows": list(proof(donor, woven, ownership, startup, args.arms, args.recipes)),
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
