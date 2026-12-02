"""Build the graded 895 plan with the `hash-tail-fold` transform appended (one 16-round build).

Reuses the graded replay of scripts/research/graded_root_prefixes.py: the archived R3 address
forms are rematched and checked, the kernel is replayed on both header layouts for four seeds
with the protected memory frame, and the machine-to-SSA dataflow replay must prove it. Writes
`r16-<label>.{ssa,kernel,plan}.json` and `results.json` under --out; run
`./scripts/check_upstream.sh --strict --kernel OUT/r16-<label>.kernel.json` afterwards.

    uv run python -m scripts.research.hash_tail_fold_895 --out DIR [--control]

`--control` also builds the unchanged plan (a second 16-round build).
"""

import argparse
import json
from pathlib import Path

from scripts.research.graded_root_prefixes import (
    BATCH,
    GROUPS,
    HEIGHT,
    SEED,
    archived_address_choices,
    measure,
    write,
)
from solver.emission_plan import expand_plan

RULE = "hash-tail-fold"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--control", action="store_true", help="also build the plan without the rule")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    seed = json.loads(SEED.read_text())
    access = expand_plan(seed, 16, GROUPS, HEIGHT)
    archived = seed["build_options"]
    _, address_check = archived_address_choices(access, archived, args.out)
    variants = {"hash-tail-fold": dict(archived, transform=list(archived["transform"]) + [RULE])}
    if args.control:
        variants = {"incumbent": archived, **variants}
    results = {"seed_plan": str(SEED), "forest_height": HEIGHT, "batch_size": BATCH, "measurements": []}
    for label, options in variants.items():
        result = measure(access, options, 16, label, args.out, address_check)
        results["measurements"].append(result)
        write(args.out / "results.json", results)
        print(
            f"{label:16} {result['cycles']:4} cycles (scheduled {result['scheduled_cycles']}), "
            f"{result['peak_live']} live, slots {result['slots']}, sites {result['transform_sites']}, "
            f"{result['dataflow']}",
            flush=True,
        )


if __name__ == "__main__":
    main()
