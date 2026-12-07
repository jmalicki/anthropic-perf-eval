"""Compare stored and computed compact-record continuations on the canonical child graph."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compact-child-record"))
from build import compact_options, emit


def configure(arm, groups):
    plan, options = compact_options(True)
    if arm == "original":
        return plan, options
    shallow, source, target = options["packet_records"]
    shallow.update(tree_resident=7, tree_resident_restore=True)
    source.update(offset=384, lease_values=True)
    target.update(offset=0)
    if arm == "reorder":
        return plan, options
    anchor = {"field": 1, "target_depth": 7, "chain_setup_offsets": True, "share_staging_address": True}
    source.update(lookbehind=True, fields=[0, 2, 3], anchor=anchor)
    if arm != "width":
        target.update(lookup="anchor", anchor_users=list(range(32 - groups, 32)))
        options["packet_address_reuse_prefix"][7] = 32 - groups
        if arm == "copy-flow":
            target["digit_flow"] = True
        if arm == "direct":
            anchor["direct_words"] = True
    return plan, options


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("arm", choices=["original", "reorder", "width", "copy", "copy-flow", "direct"])
    parser.add_argument("--groups", type=int, choices=range(1, 33), default=32)
    args = parser.parse_args()
    emit(args.output, True, *configure(args.arm, args.groups))
