#!/usr/bin/env python3
"""Cross-check a scheduler JSON's select latencies against the CP-SAT model exported from the same build.

The time-indexed bound (time_indexed_bound.py ``--fma-latency``) gives a SelectChoice latency 2 on
its multiply-add path. That is sound only where the model has it too: model.rs section 5d adds
``select_fma_extra_{select}_{consumer}`` rows exactly for selects with a sub_temp_vreg. This script
reads those row names from the exported model (``CPSAT_EXPORT_MODEL=x.pb``, constraint names
kept) and compares, op by op, with the JSON: the field ``select_result_latency`` when present,
else the legacy proxy ``select_fma_vector_ops == 2``. Model op index k is the k-th entry of the
JSON's ``ssa_ops`` (checked: the ``select_choice_k`` variables must be exactly the JSON's selects).

This check requires the optimized select mode. An SSA sink has no consumer rows, so its
result latency is reported as unverified. A JSON whose pair fully passes may be used with
``time_indexed_bound.py --legacy-fma-field``.

Run: uv run python -m scripts.research.check_select_latency SCHED.json=MODEL.pb [...]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def check(json_path: str, pb_path: str) -> tuple[bool, str]:
    from ortools.sat import cp_model_pb2

    d = json.loads(Path(json_path).read_text())
    m = cp_model_pb2.CpModelProto()
    m.ParseFromString(Path(pb_path).read_bytes())
    delayed = {int(match[1]) for c in m.constraints if (match := re.fullmatch(r"select_fma_extra_(\d+)_(\d+)", c.name))}
    chosen = {int(match[1]) for v in m.variables if (match := re.fullmatch(r"select_choice_(\d+)", v.name))}
    ops = d["ssa_ops"]
    sel = {k for k, o in enumerate(ops) if o["opcode"] == "select_choice"}
    if sel and not chosen:
        return False, "UNVERIFIED: model has no select_choice variables; use --select-choice optimize"
    if sel != chosen:
        return (
            False,
            f"MISMATCH: select positions differ from the model's select_choice vars ({len(sel)} vs {len(chosen)})",
        )

    def lat2(o):
        if "select_result_latency" in o:
            return o["select_result_latency"] == 2
        return o.get("select_fma_vector_ops") == 2

    two = {k for k in sel if lat2(ops[k])}
    src = "select_result_latency" if all("select_result_latency" in ops[k] for k in sel) else "legacy proxy"
    reader_deps = {p for o in ops if o.get("engine") != "barrier" for p in o.get("dep_ids", ())}
    observed = {k for k in sel if ops[k]["id"] in reader_deps} | delayed
    mismatch = (two ^ delayed) & observed
    unseen = sel - observed
    summary = f"selects {len(sel)}, latency 2 in JSON ({src}) {len(two)}, in model consumer rows {len(delayed)}"
    if mismatch:
        return (
            False,
            f"{summary}: MISMATCH json-only {sorted(two & mismatch)[:5]} model-only {sorted(delayed & mismatch)[:5]}",
        )
    if unseen:
        return False, f"{summary}: UNVERIFIED for {len(unseen)} selects without consumer rows {sorted(unseen)[:5]}"
    return True, f"{summary}: MATCH"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    bad = 0
    for pair in argv:
        js, _, pb = pair.partition("=")
        ok, msg = check(js, pb)
        bad += not ok
        print(f"{js}: {msg}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
