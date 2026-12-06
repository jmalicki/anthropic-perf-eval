"""Rebuild and replay the ordinary R9 carry with paid four-way native bias choices."""

import argparse
import gzip
import json
import random
from collections import Counter
from hashlib import sha256
from pathlib import Path

import problem as local
from upstream.tests import frozen_problem as frozen

import scheduler_rs
from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan


def check(tape, model, seed):
    random.seed(seed)
    tree = model.Tree.generate(10)
    case = model.Input.generate(tree, 256, 16)
    image = model.build_mem_image(tree, case)
    initial = image.copy()
    expected = list(model.reference_kernel2(image.copy(), {}))[-1]
    machine = model.Machine(
        initial, tape, model.DebugInfo(scratch_map={}), n_cores=model.N_CORES
    )
    machine.enable_pause = False
    machine.enable_debug = False
    machine.run()
    assert machine.mem[: image[5]] == image[: image[5]], (
        model.__name__,
        seed,
        "header/tree",
    )
    assert (
        machine.mem[image[6] : image[6] + 256] == expected[image[6] : image[6] + 256]
    ), (model.__name__, seed, "values")
    return {"layout": model.__name__, "seed": seed, "cycles": machine.cycle}


def run(plan, out):
    options = dict(plan["build_options"])
    options["address_forms"] = {
        f"r3.g{i}": c for i, c in enumerate(plan["incumbent"]["address_encoding"])
    }
    emission = expand_plan(plan, 16, 32, 10)
    baseline_sites = options["packet_address_full_bias_sites"]
    cases = [("optimize", k) for k in (0, 1, 8, 16, 32)] + [
        ("load", k) for k in (0, 1, 5, 6, 32)
    ]
    result = []
    for const, count in cases:
        sites = [*baseline_sites, *[[9, i] for i in range(count)]]
        tape, stats = build_kernel_with_args(
            emission_plan=emission,
            verbose=False,
            **(
                options
                | {"packet_address_full_bias_sites": sites, "const_choice": const}
            ),
        )
        engine = Counter(e for row in tape for e, slots in row.items() for _ in slots)
        digest = sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
        record = {
            "const_choice": const,
            "groups": list(range(count)),
            "cycles": stats["cycles"],
            "issues": dict(engine),
            "pooled_lanes": engine["alu"] + 8 * engine["valu"],
            "sha256": digest,
            "replay": [
                check(tape, model, seed)
                for model in (frozen, local)
                for seed in (123, 9241)
            ],
        }
        print(json.dumps(record, sort_keys=True), flush=True)
        if count in (0, 32):
            packed = gzip.compress(
                json.dumps({"instrs": tape}, separators=(",", ":")).encode(), mtime=0
            )
            (out / f"{const}-{count}.kernel.json.gz").write_bytes(packed)
        result.append(record)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--plan", type=Path, default=Path("docs/studies/stage1-graded-883-plan.json")
    )
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True)
    plan = json.loads(args.plan.read_text())
    result = run(plan, args.out)
    receipt = {
        "extension": sha256(Path(scheduler_rs.__file__).read_bytes()).hexdigest(),
        "variants": result,
    }
    (args.out / "r9-paid-counts.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    main()
