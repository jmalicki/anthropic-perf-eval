import argparse
import sys, json, os
import subprocess
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "docs/research/compact-child-record"))
import build
from solver.emission_plan import expand_plan
from solver.count_bounds.replay import replay
from scripts.memory_contract_report import report
from generate_ssa_kernel import save_kernel_to_json
from hashlib import sha256
from kernel_build_args import build_kernel_with_args

base_build = build.build_kernel_with_args
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("arm")
parser.add_argument("groups", type=int)
parser.add_argument("output", type=Path)
parser.add_argument("--bank-count", type=int, help="number of distinct round-robin bank leases")
parser.add_argument("--reuse-from", type=Path, help="price compatible banks on an existing compiler calendar")
parser.add_argument("--emit-only", action="store_true", help="export the transformed SSA before physical allocation")
args = parser.parse_args()
if args.reuse_from and (args.bank_count is not None or args.arm != "bank-mutable"):
    parser.error("--reuse-from expects bank-mutable and discovers its own bank count")
arm, n, out = args.arm, args.groups, args.output.resolve()
if args.bank_count is not None:
    max_banks = min(n, 5 if "apart" in arm else 8)
    if not arm.startswith("bank") or not 1 <= args.bank_count <= max_banks:
        parser.error("--bank-count requires a routed arm and must fit the existing bank lease")
out.mkdir(exist_ok=True)


def wrapper(**o):
    if "GROUP_WINDOW" in os.environ:
        o["greedy_groups_in_flight"] = int(os.environ["GROUP_WINDOW"])
    if "BARRIERS" in os.environ:
        o["greedy_barriers"] = os.environ["BARRIERS"]
    d3, d5, d7 = o["packet_records"]
    d7.update(offset=0, tree_resident=127, tree_resident_restore=True, lease_values=False, restore_after_lookup=True)
    if "inverse" in arm:
        d7["restore_from_fields"] = True
    if "relocate" not in arm:
        d5.update(
            fields=[6, 0, 1],
            anchor={
                "field": 2,
                "target_depth": 7,
                "per_descendant": True,
                "coupled_child": True,
                "share_staging_address": True,
                "chain_setup_offsets": True,
            },
        )
        if os.environ.get("NO_SHARE"):
            d5["anchor"]["share_staging_address"] = False
        if os.environ.get("NO_CHAIN"):
            d5["anchor"]["chain_setup_offsets"] = False
        d7.update(lookup="anchor", anchor_users=list(range(32 - n, 32)))
        o["packet_address_reuse_prefix"][7] = 32 - n
    if "mutable" in arm:
        d7.update(tree_resident_restore=False, restore_after_lookup=False)
        o["memory_contract"] = "graded"
    if arm.startswith("bank"):
        banks = args.bank_count or min(n, 8)
        d5["anchor_banks"] = [
            {"offset": i * 24, "users": list(range(32 - n + i, 32, banks)), "demanded_views": True}
            for i in range(banks)
        ]
        if args.reuse_from:
            # The native scheduler and Python CP-SAT can link different OR-Tools builds.
            study = Path(__file__).with_name("bank_placement.py")
            placement = json.loads(subprocess.check_output([sys.executable, study, args.reuse_from]))
            if len(placement["banks"]) > min(n, 8):
                raise ValueError("routed placement exceeds the eight-bank limit")
            if sorted(g for owners in placement["banks"] for g in owners) != list(range(32 - n, 32)):
                raise ValueError("routed group set differs from the source calendar")
            d5["anchor_banks"] = [
                {"offset": i * 24, "users": users, "demanded_views": True} for i, users in enumerate(placement["banks"])
            ]
            (out / "placement.json").write_text(json.dumps(placement, indent=2) + "\n")
        if "apart" in arm:
            banks = args.bank_count or min(n, 5)
            d5["anchor_banks"] = [
                {
                    "offset": i * 48,
                    "child_offset": i * 48 + 24,
                    "users": list(range(32 - n + i, 32, banks)),
                    "demanded_views": True,
                }
                for i in range(banks)
            ]
        o["packet_strided_selects"] = [e for e in o["packet_strided_selects"] if e[0] != 6 or e[1] < 32 - n]
    if os.environ.get("PACK_READS"):
        visits = {int(r) for r in os.environ["PACK_READS"].split(",")}
        o["packet_strided_selects"] = [e for e in o["packet_strided_selects"] if e[0] not in visits]
    if "relocate" not in arm:
        # Explicit seven-word layout; do not request the original child-site ordinal
        # after replacing the eligible group's R6 source.
        o["transform"] = [x for x in o["transform"] if x != "route-lanes-scratch-one"]
        o.pop("route_lane_sites", None)
    o["output_json"] = str(out / "ssa.json")
    if args.emit_only:
        from kernel_build_args import args_to_build_kwargs
        from scheduler_rs import build_tick_tock_kernel_ssa

        build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**o) | {"emit_only": True}))
        sys.exit(0)
    tape, stats = base_build(**o)
    save_kernel_to_json(tape, out / "kernel.json", 10, 256, 16, 123, memory_contract="graded")
    if "mutable" in arm:
        from graded import test

        test(out)
        sys.exit()
    frame = report(out / "kernel.json", layouts="all")
    c = Counter(e for b in tape for e, ss in b.items() for _ in ss)
    s = json.load(open(out / "ssa.json"))
    stages = Counter(
        ((op.get("region") or {}).get("round"), op["engine"], op["opcode"])
        for op in s["ssa_ops"]
        if op.get("cycle", -1) >= 0
    )
    res = dict(
        cycles=len(tape),
        arithmetic=c["alu"] + 8 * c["valu"],
        issued=c,
        peak=stats["peak_live"],
        frame=frame["ok"],
        vload={r: stages[r, "load", "vload"] for r in [5, 6, 7, 8, 9]},
        replay=replay(out / "kernel.json", out / "ssa.json"),
        ssa_sha=sha256((out / "ssa.json").read_bytes()).hexdigest(),
    )
    (out / "receipt.json").write_text(json.dumps(res, indent=2))
    print(res)
    sys.exit()


build.build_kernel_with_args = wrapper
build.build(out, True)
