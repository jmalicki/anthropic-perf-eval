"""Build all complete placements of two independently configured native packet tables."""

import argparse
from copy import deepcopy
import json
from pathlib import Path

from scripts.emission_record_choices import linked_placements
from solver.count_bounds.linked_packet_placement import offers, verify_fields
import subprocess
import sys
from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import simulate_samples
from verification.kernel_dataflow import check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True)
    records = [dict(depth=3, offset=0, fields=[1, 2, 0]), dict(depth=5, offset=24, fields=[0, 2, 1], lease_values=True)]
    options = dict(
        rounds=7,
        batch_size=64,
        forest_height=6,
        use_greedy=True,
        values_only=True,
        merge_hash_stages=True,
        index_form="mirrored",
        packet_address_reuse_prefix=[0] * 5 + [8, 0],
        packet_address_full_bias_sites=[(5, i) for i in range(8)],
        transform=["coalesce-loads", "pure-cse", "header-read", "pointer-increments", "late-pure-cse"],
    )

    def build(name, table):
        path = args.out / f"{name}.ssa.json"
        tape, stats = build_kernel_with_args(**options, packet_records=table, output_json=str(path))
        kernel_path = args.out / f"{name}.kernel.json"
        save_kernel_to_json(tape, str(kernel_path), 6, 64, 7, 123, values_only=True)
        export = json.loads(path.read_text())
        kernel = json.loads(kernel_path.read_text())
        assert check(kernel, export).ok
        samples = simulate_samples(kernel, seeds=(123, 9241))
        return export, dict(cycles=stats["cycles"], samples=samples)

    original, whole = build("original", records)
    coverage, links, choices = linked_placements(original, {"packet_records": records})
    assert len(links) == 1 and len(choices) == 4 and sorted(coverage.values()) == [64, 64]
    wrong = deepcopy(records)
    wrong[0]["offset"] += 1
    try:
        offers(original, wrong, 127, 64)
    except ValueError as e:
        assert "actual SSA gather" in str(e)
    else:
        raise AssertionError("accepted a mismatched descriptor")
    missing = deepcopy(original)
    one = next(op for op in missing["ssa_ops"] if op["opcode"] == "vload" and op.get("region", {}).get("depth") == 5)
    one["mem_deps"] = []
    try:
        offers(missing, records, 127, 64)
    except ValueError as e:
        assert "store coverage" in str(e)
    else:
        raise AssertionError("accepted a gather without its producer proof")
    results = {}
    files = {}
    for (pair, delta, rest), table in choices.items():
        assert rest == 0 and pair == (3, 5)
        name = "original" if delta == 0 else f"shift-{delta}"
        emitted, full = (original, whole) if delta == 0 else build(name, table)
        assert verify_fields(original, emitted, records, table) == 120
        results[delta] = dict(whole=full)
        files[delta] = args.out / f"{name}.ssa.json"
    # Isolate the native extension and the Python OR-Tools library in separate processes.
    solver = Path(__file__).with_name("exact_cut.py")
    process = subprocess.run([sys.executable, str(solver), *map(str, files.values())], capture_output=True, text=True)
    if process.returncode:
        raise RuntimeError(process.stderr)
    optima = json.loads(process.stdout)
    for delta, path in files.items():
        results[delta]["cut"] = optima[path.name]
    print(json.dumps(dict(coverage=coverage, results=results), sort_keys=True))


if __name__ == "__main__":
    main()
