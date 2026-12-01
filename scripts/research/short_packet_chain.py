"""Compare explicit native depth-5 and depth-7 records with and without a physical-address handoff."""

import argparse
import json
from collections import Counter
from functools import cache
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import match_sites, materialise
from scripts.inspect_schedule import slot_effects
from scripts.study_bank_pointer import simulator_check
from scripts.verify_address_execution_contracts import PLAN
from solver.emission_plan import expand_plan


def lease(schedule, records):
    """Check the fixed external frame and all possible record keys on both headers."""
    ops = schedule["ssa_ops"]
    defs = {int(o["dest"][1:-2]): o for o in ops if o.get("dest")}

    zero = next(
        (v for v in schedule["vregs"] if v["id"] == 0 and v["address"] == 0), None
    )
    scratch_zero_unwritten = zero is not None and all(
        a > 0
        for o in schedule["ops"]
        for a, n in slot_effects(o["engine"], o["slot"])[0]
    )

    @cache
    def affine(v):
        if v == 0 and v not in defs and scratch_zero_unwritten:
            return 0, 0
        o = defs.get(v)
        if not o:
            return None
        if o["opcode"] in ("const", "const_choice"):
            return 0, o["srcs"][0]["Imm"]
        args = [affine(src["VReg"]["id"]) for src in o["srcs"] if "VReg" in src]
        if o["opcode"] == "load" and args in ([(0, 4)], [(0, 5)], [(0, 6)]):
            return args[0][1], 0
        if (
            o["opcode"] == "+"
            and len(args) == 2
            and None not in args
            and not all(a[0] for a in args)
        ):
            return max(a[0] for a in args), sum(a[1] for a in args)
        return None

    depths = {r["depth"] for r in records}
    writes = []
    inputs = []
    outputs = []
    lookups = []
    other = []
    for o in ops:
        if not o["srcs"] or "VReg" not in o["srcs"][0]:
            continue
        src = o.get("source_info") or {}
        op = o["opcode"]
        tag = src.get("phase")
        t = o["cycle"]
        base = affine(o["srcs"][0]["VReg"]["id"])
        if tag == "load_data" and op == "vstore" and base and base[0] == 5:
            writes.append((t, base[1]))
        elif tag == "load_data" and op == "vload" and base and base[0] == 6:
            inputs.append((t, base[1]))
        elif tag == "store_data" and op == "vstore" and base and base[0] == 6:
            outputs.append((t, base[1]))
        elif op == "vload" and tag == "tree_access" and src["round"] % 11 in depths:
            lookups.append((t, src["round"] % 11))
        elif o["engine"] == "store":
            other.append(o["id"])
    if other or len(inputs) != 32 or len(outputs) != 32:
        raise ValueError(
            f"unsupported access inventory: {len(writes)}/{len(inputs)}/{len(outputs)}, other {other}"
        )
    extent = max(r["offset"] + (3 + int("anchor" in r)) * (1 << r["depth"]) for r in records)
    if (
        len(writes) != (extent + 7) // 8
        or {a for _, a in writes} != set(range(0, extent, 8))
        or {a for _, a in inputs} != set(range(0, 256, 8))
        or {a for _, a in outputs} != set(range(0, 256, 8))
    ):
        raise ValueError("setup or external frame does not cover the declared ranges")

    def overlaps(a, b):
        return a < b + 8 and b < a + 8

    if any(r > w for r, a in inputs for w, b in writes if overlaps(256 + a, b)):
        raise ValueError("setup may overwrite an unconsumed input")
    by_depth = Counter(d for _, d in lookups)
    if by_depth != {d: 256 * len(range(d, 16, 11)) for d in depths}:
        raise ValueError(f"unexpected lookup groups {by_depth}")
    for record in records:
        depth, base = record["depth"], record["offset"]
        width = 3 + int("anchor" in record)
        if record.get("lookbehind"):
            base -= 8 - width
        # The source emitter uses native node order. Both memory contracts
        # place V=I+256; every eight-word read fits within the two arrays.
        starts = range(base, base + width * (1 << depth), width)
        if min(starts) < 0 or max(starts) + 8 > 512:
            raise ValueError("read outside the storage contract")
        first = min(t for t, d in lookups if d == depth)
        last = max(t for t, d in lookups if d == depth)
        relevant = [t for t, b in writes if any(overlaps(a, b) for a in starts)]
        if max(relevant) >= first:
            raise ValueError(f"depth{depth}: read before complete setup")
        restores = [t for t, b in outputs if any(overlaps(a, 256 + b) for a in starts)]
        if restores and min(restores) < last:
            raise ValueError(f"depth{depth}: final store before last possible read")
    return {
        "setup_vstores": len(writes),
        "input_vloads": len(inputs),
        "final_vstores": len(outputs),
        "latest_initial_value_read": max(t for t, _ in inputs),
        "first_final_value_write": min(t for t, _ in outputs),
        "lookup_ranges": {
            d: [
                min(t for t, k in lookups if k == d),
                max(t for t, k in lookups if k == d),
            ]
            for d in sorted(depths)
        },
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    offsets = {5: 0, 7: 96, 3: 480}
    plan = json.loads(PLAN.read_bytes())
    options = plan["build_options"]
    emission = expand_plan(plan, 16, 32, 10)
    options = options | {
        "execution_contract": "graded",
        "packet_groups": 0,
        "shallow_packet_groups": None,
        "packet_levels": 2,
        "packet_third_level_groups": None,
        "packet_grandchild_bank_limit": None,
        "packet_address_flow_bias": False,
        "deep_pointer_mode": "window-flow",
        "deep_pointer_prefix": [32 if i == 9 else 0 for i in range(16)],
        "packet_records": [
            {
                "depth": d,
                "offset": a,
                "fields": [0, 1, 2],
                "lease_values": a + 3 * (1 << d) + 5 > 256,
            }
            for d, a in offsets.items()
        ],
        "transform": [t for t in options["transform"] if t != "packet-grandchild-bank"],
    }
    result = {}
    for name, reuse in (
        ("direct", None),
        ("carry", [32 if i in (5, 7, 9) else 0 for i in range(16)]),
    ):
        opts = options | {"packet_address_reuse_prefix": reuse}
        for form in ("initial", "rebound"):
            stem = f"{name}-{form}"
            ssa = args.out / (stem + ".ssa.json")
            tape, stats = build_kernel_with_args(
                emission_plan=emission,
                output_json=str(ssa.resolve()),
                verbose=False,
                **opts,
            )
            graph = json.loads(ssa.read_bytes())
            save_kernel_to_json(
                tape, str(args.out / (stem + ".kernel.json")), 10, 256, 16, 123
            )
            result[stem] = {
                **simulator_check(tape),
                "peak": stats["peak_live"],
                "slots": dict(Counter(o["engine"] for o in graph["ops"])),
                "lease": lease(graph, opts["packet_records"]),
            }
            if form == "initial":
                sites = sorted(
                    (s for s in match_sites(graph) if s["region"]["round"] == 3),
                    key=lambda s: s["region"]["group"],
                )
                if not sites:
                    result[f"{name}-rebound"] = {
                        "status": "incumbent round-3 address cone absent"
                    }
                    break
                opts.update(
                    materialise(
                        {
                            str(s["address"]): f
                            for s, f in zip(sites, "aa" + "b" * 30, strict=True)
                        },
                        graph,
                    )
                )
    for name, anchor, consume in [
        ("packed", False, False),
        ("pointer-ignored", True, False),
        ("pointer-used", True, True),
    ]:
        source = {"depth": 5, "offset": 0, "fields": [0, 1, 2]}
        target = {"depth": 7, "offset": 128 if anchor else 96, "fields": [0, 1, 2],
                  "lookbehind": True, "lease_values": True}
        if anchor:
            source["anchor"] = {"field": 3, "target_depth": 7}
        if consume:
            target["lookup"] = "anchor"
        records = [source, target]
        opts = options | {"packet_records": records, "deep_pointer_mode": "off",
                          "deep_pointer_prefix": None, "packet_address_reuse_prefix": None}
        ssa = args.out / (name + ".ssa.json")
        tape, stats = build_kernel_with_args(emission_plan=emission, output_json=str(ssa.resolve()),
                                             verbose=False, **opts)
        graph = json.loads(ssa.read_bytes())
        save_kernel_to_json(tape, str(args.out / (name + ".kernel.json")), 10, 256, 16, 123)
        result[name] = {
            **simulator_check(tape),
            "peak": stats["peak_live"],
            "slots": dict(Counter(o["engine"] for o in graph["ops"])),
            "lease": lease(graph, records),
        }
    (args.out / "summary.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
