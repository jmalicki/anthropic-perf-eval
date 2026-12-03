"""Compiler-emitted D3/D5 record variants: is the one-FMA D5 address already expressible?

The emitter's packet records (`packet_records`, scheduler_rs/src/kernel_builder/packet_setup.rs)
support a depth-3 record with an anchor to the depth-5 records. Two of its anchor layouts give
the D5 record address:

* `anchor` (one pointer per D3 record): `digit = FMA(b3, 2, b4)`, `addr = FMA(digit, -stride,
  anchor)`: two dependent FMAs, today's native shape.
* `half` (two half-anchors per D3 record, one per D4 child): `half = select(b3, lr, rr)`,
  `addr = FMA(b4, -stride, half)`: one VSELECT and one FMA, the 864's cost (the 864 folds the
  half choice into its stride table instead of a fifth word).

This script builds the 16-round recipe of docs/studies/stage1-mixed-record-972-plan.json with
records for every group in each variant, replays every kernel on both header layouts for four
seeds with the protected frame, requires the machine-to-SSA dataflow proof, and reports cycles,
issue counts and the per-group warm D5 cone.

    uv run python -m scripts.research.record_anchor_trials --out DIR [--variants anchor,half]
"""

import argparse
import hashlib
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.research.graded_root_prefixes import BATCH, GROUPS, HEIGHT, check_frame
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check, format_report

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "docs/studies/stage1-mixed-record-972-plan.json"
ENGINES = ("alu", "valu", "load", "store", "flow")


def records(variant):
    d3 = {
        "depth": 3,
        "offset": 0,
        "fields": [0, 1, 2],
        "anchor": {"field": 3, "target_depth": 5, **({"half_anchors": True} if variant == "half" else {})},
    }
    stride3 = 5 if variant == "half" else 4
    d5 = {"depth": 5, "offset": 8 * stride3, "fields": [2, 0, 1], "lookup": "anchor"}
    return [d3, d5]


def options(variant):
    seed = json.loads(SEED.read_text())
    opts = dict(seed["build_options"])
    opts.pop("address_forms", None)
    # Address and bank rules are tuned to the seed's mixed record users; leave them out so
    # the variants differ only in the D3/D5 record layout.
    opts["transform"] = [
        t for t in opts["transform"] if t not in ("affine-packet-address", "two-bit-path", "packet-grandchild-bank")
    ]
    opts.update(
        packet_records=records(variant),
        affine_packet_limit=None,
        two_bit_path_prefix=None,
        packet_grandchild_bank_limit=None,
    )
    return seed, opts


def measure(variant, out, *, rounds=16, raw_tree=None, carry=False, overlap=()):
    seed, opts = options(variant)
    if rounds != 16:
        from scripts.research.nwa_small import reduce_plan

        seed = reduce_plan(seed | {"build_options": opts}, rounds)
        opts = seed["build_options"]
    if raw_tree:
        anchor = {"field": 3, "target_depth": 7, "raw_tree": True}
        if raw_tree == "direct":
            anchor["direct_words"] = True
        if raw_tree == "half":
            anchor["half_anchors"] = True
        if raw_tree == "four":
            anchor["per_descendant"] = True
        opts["packet_records"][1]["anchor"] = anchor
    if overlap:
        if 4 in overlap:
            opts["packet_records"][0]["fields"] = [2, 0, 1]
        opts["packet_strided_selects"] = [
            [depth, group, 2] for depth in sorted(set(overlap)) for group in range(GROUPS)
        ]
    if carry:
        opts.update(
            deep_pointer_mode="window-flow", deep_pointer_prefix=[32 if 7 <= r <= 10 else 0 for r in range(rounds)]
        )
    rows = expand_plan(seed, rounds, GROUPS, HEIGHT)
    ssa = out / f"{variant}.ssa.json"
    instrs, stats = build_kernel_with_args(
        output_json=str(ssa), forest_height=HEIGHT, batch_size=BATCH, emission_plan=rows, verbose=False, **opts
    )
    if stats["budget_exceeded"] or stats.get("relaxed_scratch"):
        raise AssertionError(f"{variant}: not a legal schedule")
    samples = check_frame(instrs, rounds)
    kernel = out / f"{variant}.kernel.json"
    save_kernel_to_json(instrs, kernel, HEIGHT, BATCH, rounds, 1, values_only=True)
    report = check(json.loads(kernel.read_text()), json.loads(ssa.read_text()))
    if not report.ok:
        raise AssertionError(format_report(report))
    (out / f"{variant}.options.json").write_text(json.dumps(opts, indent=1) + "\n")
    return {
        "variant": variant,
        "cycles": max(s["cycles"] for s in samples),
        "scheduled": stats["cycles"],
        "peak_live": stats["peak_live"],
        "slots": {e: sum(len(b.get(e, ())) for b in instrs) for e in ENGINES},
        "dataflow": format_report(report).splitlines()[1].strip(),
        "sha256": hashlib.sha256(json.dumps(instrs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--variants", default="anchor,half")
    ap.add_argument("--raw-tree", choices=("single", "half", "four", "direct"))
    ap.add_argument("--overlap", type=int, nargs="+", choices=(4, 6), default=[])
    ap.add_argument("--carry", action="store_true", help="continue the native heap pointer through D10")
    ap.add_argument("--rounds", type=int, choices=(8, 9, 10, 16), default=16)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    results = []
    for v in a.variants.split(","):
        r = measure(v, a.out, rounds=a.rounds, raw_tree=a.raw_tree, carry=a.carry, overlap=a.overlap)
        results.append(r)
        print(json.dumps(r), flush=True)
    (a.out / "results.json").write_text(json.dumps(results, indent=1) + "\n")


if __name__ == "__main__":
    main()
