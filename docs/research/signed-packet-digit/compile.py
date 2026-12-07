"""Compile the same full packet workload with alternative address representations."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compact-child-record"))
from build import compact_options, emit


def compile_arm(out, arm, complete_groups, fold_mux, assemble_r6):
    plan, options = compact_options(True)
    if arm == "split":
        parent, starts, window, fields = [8, 6, 7], [3, 0, 9, 12], 6, [2, 0, 1]
        affine = dict(signed_steps=[-3, 3])
    elif arm == "aligned":
        parent, starts, window, fields = [2, 0, 1], [9, 6, 3, 0], 0, [5, 3, 4]
        affine = dict(joint_digit_stride=3)
    else:
        parent, starts, window, fields = [2, 0, 1], [3, 6, 9, 12], 0, [2, 0, 1]
        affine = dict(joint_digit_stride=-3)
        if arm == "signed":
            affine["signed_digit_bias"] = True
    shared = dict(
        row_words=15,
        legacy_start=window,
        starts=starts,
        parent_fields=parent,
        descendant_fields=[[start + field for field in fields] for start in starts],
        **affine,
    )
    _, _, later = options["packet_records"]
    options["packet_records"] = [dict(depth=3, offset=0, fields=parent, shared=shared, lease_values=True), later]
    options["packet_address_reuse_prefix"] = [32 if visit in (7, 9) else 0 for visit in range(16)]
    options["address_forms"].update({f"r14.g{group}": "b" for group in range(32)})
    options["packet_address_full_bias_sites"] = [(7, group) for group in range(complete_groups)]
    if not fold_mux:
        options["transform"] = [name for name in options["transform"] if name != "parallel-mux-fma"]
    assemble_r6 = assemble_r6 or arm == "aligned"
    if assemble_r6:
        # Interior child columns need a different scratch readout.
        options["packet_strided_selects"] = [site for site in options["packet_strided_selects"] if site[0] != 6]
        options["transform"].remove("route-lanes-scratch-one")
        options.pop("route_lane_sites")
    emit(out, not assemble_r6, plan, options)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("arm", choices=("split", "joint", "signed", "aligned"))
    parser.add_argument("--complete-groups", type=int, choices=range(33), default=0, metavar="0..32")
    parser.add_argument("--keep-muxes", action="store_true", help="Disable the later parallel-mux-fma fold.")
    parser.add_argument("--assemble-r6", action="store_true", help="Assemble round-six children in ordinary vectors.")
    args = parser.parse_args()
    compile_arm(args.out, args.arm, args.complete_groups, not args.keep_muxes, args.assemble_r6)
