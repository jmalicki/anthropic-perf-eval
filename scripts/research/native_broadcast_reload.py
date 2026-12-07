"""Build and replay a native broadcast reload control under one deterministic budget."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import match_sites, materialise
from solver.count_bounds.replay import simulate_samples
from verification.kernel_dataflow import check


def plan_options(path, out):
    plan = json.loads(path.read_text())
    options = dict(plan["build_options"], emission_plan=plan)
    options.update(forest_height=plan["forest_height"], batch_size=8 * plan["groups"], rounds=plan["rounds"])
    encoding = plan["incumbent"].get("address_encoding")
    if encoding is not None:
        raw_path = out / "address-source.ssa.json"
        prebuild = dict(options, use_greedy=True, broadcast_reload_limit=0, force_broadcast_reload=False)
        build_kernel_with_args(**prebuild, output_json=str(raw_path), verbose=False)
        graph = json.loads(raw_path.read_text())
        sites = sorted(match_sites(graph), key=lambda site: site["region"]["group"])
        if len(sites) != len(encoding):
            raise ValueError(f"found {len(sites)} address sites for the plan's {len(encoding)} saved forms")
        options.update(materialise({str(site["address"]): form for site, form in zip(sites, encoding)}, graph))
    return options


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("greedy", "off", "choose", "force"), required=True)
    parser.add_argument("--plan", type=Path, help="use the given pinned full-kernel plan")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--deterministic-time", type=float, default=2.0)
    parser.add_argument("--limit", type=int, default=2)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.plan:
        options = plan_options(args.plan, args.out)
    else:
        options = {
            "forest_height": 5,
            "batch_size": 16,
            "rounds": 3,
            "values_only": True,
            "index_form": "mirrored",
            "execution_contract": "graded",
            "memory_contract": "frame-preserving",
            "greedy_barriers": "none",
        }
    options.update(
        use_greedy=args.mode == "greedy",
        no_cse_groups=True,
        cpsat_deterministic_time=args.deterministic_time,
        cpsat_time_limit=240,
        cpsat_workers=1,
        cpsat_random_seed=0,
        broadcast_reload_limit=args.limit if args.mode in ("choose", "force") else 0,
        force_broadcast_reload=args.mode == "force",
        use_git_sha=False,
    )
    path = args.out / f"{args.mode}.ssa.json"
    tape, stats = build_kernel_with_args(**options, output_json=str(path))
    graph = json.loads(path.read_text())
    shape = {key: options[key] for key in ("forest_height", "batch_size", "rounds", "values_only")}
    result = simulate_samples(shape | {"instrs": tape})
    proof = check(tape, graph)
    if not proof.ok:
        raise RuntimeError(proof.findings[:5])
    ports = Counter()
    for bundle in tape:
        for engine, slots in bundle.items():
            ports[engine] += len(slots)
    print(
        json.dumps(
            {
                "mode": args.mode,
                "cycles": result["cycles"],
                "bound": stats.get("lb_cycles"),
                "status": stats.get("cpsat_status"),
                "deterministic_time": stats.get("cpsat_deterministic_time"),
                "configured_deterministic_time": args.deterministic_time,
                "peak_scratch_words": stats.get("peak_live"),
                "ports": dict(ports),
                "proof": proof.ok,
                "replay": result,
                "offered_reload_sites": dict(stats.get("transform_sites") or {}).get("broadcast-reload-offers", 0),
                "sha256": hashlib.sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
                "chosen_reload_sites": dict(stats.get("transform_sites") or {}).get("broadcast-reload", 0),
            }
        )
    )


if __name__ == "__main__":
    main()
