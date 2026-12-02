#!/usr/bin/env python3
"""
Report slot usage and scratch by decile of the program (first 10% of cycles, next 10%, etc.)
from a scheduler output JSON (e.g. from generate_ssa_kernel.py --output-json scheduler_output.json).

The table includes subtype columns:
- VALU: vb (vbroadcast), FMA (multiply_add/sub), other (shiftable). vb and FMA are not shiftable.
- Flow: add_imm (ConstChoice when true), vselect (SelectChoice when false), other (e.g. jump, halt).
- Load: const (ConstChoice when Load chosen), other (vload, load, load_offset).

Usage (from project root):
  uv run python scripts/slot_usage_by_decile.py [scheduler_output.json]
  uv run python scripts/slot_usage_by_decile.py   # uses scheduler_output.json

Requires scheduler output with `ops` (and optionally `liveness_curve` for scratch).
Generate with: uv run generate_ssa_kernel.py --output-json scheduler_output.json
"""

import argparse
import json
import sys

# Slot limits per cycle (match problem.py / ISA)
SLOT_LIMITS = {
    "alu": 12,
    "valu": 6,
    "load": 2,
    "store": 2,
    "flow": 1,
}


def main():
    parser = argparse.ArgumentParser(description="Report slot usage and scratch by decile from scheduler output JSON")
    parser.add_argument(
        "input_json",
        nargs="?",
        default="scheduler_output.json",
        help="Scheduler output JSON path (default: scheduler_output.json)",
    )
    parser.add_argument(
        "--markdown",
        "-m",
        action="store_true",
        help="Output table as markdown (renders in docs/notebooks)",
    )
    args = parser.parse_args()

    try:
        with open(args.input_json) as f:
            data = json.load(f)
    except FileNotFoundError:
        print(f"Error: file not found: {args.input_json}", file=sys.stderr)
        print(
            "Generate it with: uv run generate_ssa_kernel.py --output-json scheduler_output.json",
            file=sys.stderr,
        )
        return 1
    except json.JSONDecodeError as e:
        print(f"Error: invalid JSON in {args.input_json}: {e}", file=sys.stderr)
        return 1

    total_cycles = data.get("total_cycles")
    ops = data.get("ops", [])
    liveness_curve = data.get("liveness_curve")

    if not total_cycles and ops:
        total_cycles = max(op["cycle"] for op in ops) + 1
    if not total_cycles:
        print("Error: no total_cycles and no ops in JSON", file=sys.stderr)
        return 1

    # Per-cycle slot counts (indexed by cycle)
    n = total_cycles
    alu = [0] * n
    valu_vbroadcast = [0] * n
    valu_fma = [0] * n
    valu_other = [0] * n
    load = [0] * n
    load_const = [0] * n
    load_other = [0] * n
    store = [0] * n
    flow = [0] * n
    flow_add_imm = [0] * n
    flow_vselect = [0] * n
    flow_other = [0] * n
    scratch = [0] * n  # filled from liveness_curve if present

    for op in ops:
        c = op["cycle"]
        if c < 0 or c >= n:
            continue
        eng = op.get("engine", "").lower()
        opcode = (op.get("opcode") or "").strip()

        if eng == "alu":
            alu[c] += 1
        elif eng == "valu":
            if opcode == "vbroadcast":
                valu_vbroadcast[c] += 1
            elif opcode in ("multiply_add", "-"):
                valu_fma[c] += 1
            else:
                valu_other[c] += 1
        elif eng == "load":
            load[c] += 1
            if opcode == "const":
                load_const[c] += 1
            else:
                load_other[c] += 1  # vload, load, load_offset, etc.
        elif eng == "store":
            store[c] += 1
        elif eng == "flow":
            flow[c] += 1
            if opcode == "add_imm":
                flow_add_imm[c] += 1
            elif opcode == "vselect":
                flow_vselect[c] += 1
            else:
                flow_other[c] += 1

    if liveness_curve:
        for entry in liveness_curve:
            c = entry.get("cycle", 0)
            if 0 <= c < n:
                scratch[c] = entry.get("total_live_words", 0)

    # Deciles: 0 = first 10% of cycles, 1 = next 10%, ... 9 = last 10%
    num_deciles = 10
    decile_cycles = [[] for _ in range(num_deciles)]
    for cycle in range(n):
        d = (cycle * num_deciles) // n
        if d >= num_deciles:
            d = num_deciles - 1
        decile_cycles[d].append(cycle)

    # Collect decile rows for both output formats
    rows_data = []
    for d in range(num_deciles):
        cycles = decile_cycles[d]
        if not cycles:
            continue
        c_lo, c_hi = min(cycles), max(cycles)
        cycle_range = f"{c_lo}-{c_hi}"
        n_cy = len(cycles)

        # Sum slot usage in this decile
        alu_used = sum(alu[c] for c in cycles)
        vb_used = sum(valu_vbroadcast[c] for c in cycles)
        fma_used = sum(valu_fma[c] for c in cycles)
        other_used = sum(valu_other[c] for c in cycles)
        valu_used = vb_used + fma_used + other_used
        load_used = sum(load[c] for c in cycles)
        load_const_used = sum(load_const[c] for c in cycles)
        load_other_used = sum(load_other[c] for c in cycles)
        store_used = sum(store[c] for c in cycles)
        flow_used = sum(flow[c] for c in cycles)
        flow_add_imm_used = sum(flow_add_imm[c] for c in cycles)
        flow_vselect_used = sum(flow_vselect[c] for c in cycles)
        flow_other_used = sum(flow_other[c] for c in cycles)

        alu_cap = SLOT_LIMITS["alu"] * n_cy
        valu_cap = SLOT_LIMITS["valu"] * n_cy
        load_cap = SLOT_LIMITS["load"] * n_cy
        store_cap = SLOT_LIMITS["store"] * n_cy
        flow_cap = SLOT_LIMITS["flow"] * n_cy

        alu_pct = (100.0 * alu_used / alu_cap) if alu_cap else 0
        valu_pct = (100.0 * valu_used / valu_cap) if valu_cap else 0
        load_pct = (100.0 * load_used / load_cap) if load_cap else 0
        store_pct = (100.0 * store_used / store_cap) if store_cap else 0
        flow_pct = (100.0 * flow_used / flow_cap) if flow_cap else 0

        if liveness_curve:
            scratch_avg = sum(scratch[c] for c in cycles) / n_cy
            scratch_max = max(scratch[c] for c in cycles)
            scratch_str = f"avg {scratch_avg:.0f} max {scratch_max}"
        else:
            scratch_str = "N/A (no liveness_curve)"

        alu_str = f"{alu_used}/{alu_cap} ({alu_pct:.1f}%)"
        valu_str = f"{valu_used}/{valu_cap} ({valu_pct:.1f}%)"
        flow_str = f"{flow_used}/{flow_cap} ({flow_pct:.0f}%)"
        load_str = f"{load_used}/{load_cap} ({load_pct:.0f}%)"
        store_str = f"{store_used}/{store_cap} ({store_pct:.0f}%)"

        rows_data.append(
            {
                "d": d,
                "cycle_range": cycle_range,
                "alu_str": alu_str,
                "valu_str": valu_str,
                "vb_used": vb_used,
                "fma_used": fma_used,
                "other_used": other_used,
                "flow_str": flow_str,
                "flow_add_imm_used": flow_add_imm_used,
                "flow_vselect_used": flow_vselect_used,
                "flow_other_used": flow_other_used,
                "load_str": load_str,
                "load_const_used": load_const_used,
                "load_other_used": load_other_used,
                "store_str": store_str,
                "scratch_str": scratch_str,
            }
        )

    if args.markdown:
        # Markdown table (renders in docs/notebooks)
        print(f"Slot usage and scratch by decile (total cycles = {n})")
        print(f"Input: {args.input_json}")
        print()
        print(
            "| Decile | Cycle range | ALU | VALU | VALU vb | VALU FMA | VALU other | Flow | Flow add_imm | Flow vselect | Flow other | Load | Load const | Load other | Store | Scratch |"
        )
        print("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for r in rows_data:
            print(
                f"| {r['d']} | {r['cycle_range']} | {r['alu_str']} | {r['valu_str']} | {r['vb_used']} | {r['fma_used']} | {r['other_used']} | {r['flow_str']} | {r['flow_add_imm_used']} | {r['flow_vselect_used']} | {r['flow_other_used']} | {r['load_str']} | {r['load_const_used']} | {r['load_other_used']} | {r['store_str']} | {r['scratch_str']} |"
            )
        print()
        print(
            "VALU: vb/FMA = not shiftable; other = shiftable. Flow: add_imm = ConstChoice true, vselect = SelectChoice false. Load: const = ConstChoice Load, other = vload/load/load_offset."
        )
    else:
        # Plain terminal table
        print(f"Slot usage and scratch by decile (total cycles = {n})")
        print(f"Input: {args.input_json}")
        print()
        header = (
            "Decile | Cycle range  | ALU (used/cap %) | VALU (used/cap %) | VALU vb | VALU FMA | VALU other | "
            "Flow (used/cap %) | Flow add_imm | Flow vselect | Flow other | Load (used/cap %) | Load const | Load other | Store | Scratch"
        )
        print(header)
        print("-" * len(header))
        for r in rows_data:
            row = (
                f"  {r['d']}     | {r['cycle_range']:12} | {r['alu_str']:17} | {r['valu_str']:17} | {r['vb_used']:7} | {r['fma_used']:8} | {r['other_used']:10} | "
                f"{r['flow_str']:17} | {r['flow_add_imm_used']:11} | {r['flow_vselect_used']:12} | {r['flow_other_used']:9} | "
                f"{r['load_str']:17} | {r['load_const_used']:10} | {r['load_other_used']:9} | {r['store_str']:5} | {r['scratch_str']}"
            )
            print(row)
        print()
        print("VALU breakdown: vbroadcast and FMA (multiply_add / sub) are not shiftable; other is shiftable.")
        print(
            "Flow breakdown: add_imm (ConstChoice when true), vselect (SelectChoice when false), other (e.g. jump, halt)."
        )
        print("Load breakdown: const (ConstChoice when Load chosen), other (vload, load, load_offset).")
    if not liveness_curve:
        print(
            "Scratch: run with liveness_detail=full (default when --output-json is set) to include per-cycle scratch."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
