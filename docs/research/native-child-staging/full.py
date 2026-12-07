"""Run the ordinary reserve plan through native child-staging admission."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--address-cse", action="store_true")
    args = parser.parse_args()
    raw = args.source.read_bytes()
    digest = sha256(raw).hexdigest()
    if digest != "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b":
        raise ValueError("unexpected canonical source")
    pinned = json.loads(raw)
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
    options = plan["build_options"] | {
        "rounds": 16,
        "batch_size": 256,
        "forest_height": 10,
        "address_forms": pinned["run_options"]["address_forms"],
        "use_greedy": True,
    }
    if args.address_cse:
        options["transform"] = [*options["transform"], "address-cse"]
    args.output.mkdir(parents=True)
    results = []
    for enabled in (False, True):
        path = args.output / ("child-staging.ssa.json" if enabled else "original.ssa.json")
        opts = options | {"transform": [*options["transform"], *(["compact-child-staging"] if enabled else [])]}
        tape, stats = build_kernel_with_args(emission_plan=expand_plan(plan, 16, 32, 10), output_json=str(path), **opts)
        source = json.loads(path.read_text())
        proof = check({"instrs": tape}, source)
        if not proof.ok:
            raise ValueError("native lowering verification failed")
        observed = simulate_samples(dict(instrs=tape, forest_height=10, batch_size=256, rounds=16, values_only=True))
        store_phases = Counter()
        late = Counter()
        for op in source["ssa_ops"]:
            tag = op.get("source_info") or {}
            if op["opcode"] in ("store", "vstore"):
                store_phases[tag.get("phase", "unknown")] += 1
            if tag.get("round") in (14, 15):
                late[(tag["round"], op["opcode"])] += 1
        issues = Counter()
        for bundle in tape:
            issues.update({engine: len(slots) for engine, slots in bundle.items()})
        results.append(
            {
                "enabled": enabled,
                "source_sha256": sha256(path.read_bytes()).hexdigest(),
                "tape_sha256": sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
                "cycles": observed["cycles"],
                "peak_live": stats["peak_live"],
                "proof": proof.ok,
                "replay": observed,
                "issues": dict(sorted(issues.items())),
                "store_phases": dict(sorted(store_phases.items())),
                "terminal_vloads": [late[(r, "vload")] for r in (14, 15)],
                "terminal_stores": [late[(r, "store")] + late[(r, "vstore")] for r in (14, 15)],
                "terminal_child_selects": sum(late[(r, "demanded_packet_select")] for r in (14, 15)),
            }
        )
    if results[0]["tape_sha256"] != results[1]["tape_sha256"]:
        raise ValueError("ordinary plan unexpectedly has an admitted stage")
    receipt = args.output / "receipt.json"
    receipt.write_text(
        json.dumps({"canonical_sha256": digest, "address_cse": args.address_cse, "arms": results}, indent=2) + "\n"
    )
    print(f"Verified identical full tapes and wrote {receipt}")


if __name__ == "__main__":
    main()
