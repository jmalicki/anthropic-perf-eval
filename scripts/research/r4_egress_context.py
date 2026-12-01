"""Apply an authenticated R4 egress witness to the selected exterior cut."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path

from scripts.research.ssa_slot_cut import work
from scripts.research.whole_tape_ownership import EXTERIOR


def membership(groups, index):
    return {tuple(site) for group in groups if int(group["mask"], 16) & (1 << index)
            for site in group["issues"]}


def physical(words):
    return {tuple(word[:3]) for word in words}


def check_selected_egress(retirement, old_readers, native_inputs, donor_inputs,
                          removed_native, charged_donor):
    """Use exact witnessed readers and versions, independent of SSA region names."""
    if retirement & removed_native:
        raise ValueError("R4 parity is already retired by the selected cut")
    if old_readers - removed_native:
        raise ValueError("selected cut retains a native R4 parity reader")
    if native_inputs & (removed_native | retirement):
        raise ValueError("selected cut removes a required full native R4 hash word")
    if donor_inputs - charged_donor:
        raise ValueError("selected cut omits a donor R4 offset or its paid consumer")


def apply_egress(arm, startup_arm, witness, sections):
    indices = [i for i, trial in enumerate(arm["trials"]) if set(trial["sections"]) == sections]
    if len(indices) != 1:
        raise ValueError("selected exterior sections do not identify one trial")
    index, = indices
    startup_trial = startup_arm["trials"][index]
    if set(startup_trial["sections"]) != sections:
        raise ValueError("startup retirement belongs to a different selection")

    removed_native = (set(map(tuple, arm["native_deep_issues"]))
                      | membership(arm["membership"]["released_original"], index)
                      | membership(startup_arm["membership"], index))
    charged_donor = (set(map(tuple, arm["public_deep_issues"]))
                     | membership(arm["membership"]["required_donor"], index))

    retirement = {tuple(row["issue"]) for row in witness["retired_issues"]}
    old_readers = set(map(tuple, witness["native_old_readers_all_retired"]))
    ports = witness["operand_ports"]
    if {row["item"] for row in ports} != set(range(256)) or len(ports) != 256:
        raise ValueError("expected one R4 egress witness per item")
    if physical(row["native_retired_binary_bit"] for row in ports) != retirement:
        raise ValueError("R4 witness and retirement issues disagree")
    if not old_readers or any(not row["paid_donor_consumers"] for row in ports):
        raise ValueError("R4 witness has incomplete reader evidence")
    native_inputs = physical(row["native_full_lazy_state"] for row in ports)
    donor_inputs = (physical(row["donor_paid_signed_offset"] for row in ports)
                    | physical(reader for row in ports for reader in row["paid_donor_consumers"])
                    | physical(witness["known_replaced_deep_entries"]))
    check_selected_egress(retirement, old_readers, native_inputs, donor_inputs,
                         removed_native, charged_donor)
    credit = work(retirement)
    if credit != witness["native_only_credit"]:
        raise ValueError("R4 issue price differs from the witnessed retirement")
    before = startup_trial["remaining"]
    return {"seed": witness["seed"], "header": witness["header"], "trial": index,
            "native_only_credit": credit, "before": before,
            "remaining_before_frame_and_calendar": {key: value + credit[key] for key, value in before.items()},
            "retired_native_issues": sorted(retirement),
            "verified_native_readers": len(old_readers), "verified_donor_ports": len(ports)}


def load_receipt(path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw)), hashlib.sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ownership", "startup", "egress"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--cut", required=True, help="comma-separated sections from the ownership receipt")
    args = parser.parse_args()
    sections = set(args.cut.split(","))
    if sections - set(EXTERIOR):
        parser.error("--cut names an unknown exterior section")
    ownership, ownership_sha = load_receipt(args.ownership)
    startup, startup_sha = load_receipt(args.startup)
    egress, egress_sha = load_receipt(args.egress)
    if egress.get("schema") != "r4-egress-provider/v1":
        raise ValueError("unknown R4 egress receipt schema")
    if (ownership_sha, startup_sha) != (egress["ownership_sha256"], egress["startup_sha256"]):
        raise ValueError("egress witness does not bind these ownership and startup receipts")

    rows, covered = [], set()
    for witness in egress["rows"]:
        seed, header = witness["seed"], witness["header"]
        if (seed, header) in covered:
            raise ValueError("duplicate layout/seed egress witness")
        covered.add((seed, header))
        rows.append(apply_egress(ownership["trials"][str(seed)][str(header)],
                                 startup["trials"][str(seed)][str(header)], witness, sections))
    if covered != {(seed, header) for seed in ownership["seeds"] for header in (7, 8)}:
        raise ValueError("R4 egress coverage differs from the selected ownership paths")
    print(json.dumps({"schema": "r4-selected-egress/v1", "selection": sorted(sections),
                      "egress_sha256": egress_sha, "rows": rows}, indent=2))


if __name__ == "__main__":
    main()
