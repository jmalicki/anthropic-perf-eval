"""Stage 1 of the compiler slice: certified restrictions for the scheduler's own CP-SAT model.

``python -m solver.count_bounds.pipeline SCHED.json --out cert.json`` reads the scheduler output JSON
of a validated incumbent (the greedy build that ``generate_ssa_kernel.py --count-bounds`` runs and
replays first), cuts the WHOLE program as an instance (``from_ssa.cut(..., target="scheduler")``:
no window, no pins), proves bounds at ``makespan <= U`` with U = that incumbent's makespan, checks
that the incumbent satisfies them, and writes the certificate. Exit 0 with a certificate (possibly
with no restrictions), 2 when the program is refused (reason in the output; nothing is imposed).

Why the restrictions hold for the scheduler's CP-SAT (premises; docs/research/count_bounds.md):
- every alternative that model offers at a site is in the instance (free ConstChoice is refused,
  because of its ALU-derived form; FMA paths with a shared SUB are refused);
- Stage 1 drops scratch and uses latency 1, 60 lane slots for vector work and per-engine slot counts;
  the model's lane-wise timing of shifted ops keeps every lane at or after the op's latency-1 head;
- the model's makespan is 1 + the last issue cycle, as Stage 1's M.
The scope is the model as built for these emission options (SSA ids are per emission).
"""

from __future__ import annotations

import argparse
import json
import sys

from . import bounds, from_ssa

# A certificate produced before these options existed implies their default values.
ADDRESS_REWRITE_DEFAULTS = {"pointer_immediate_limit": 0, "retain_index_header_lane": False}

# run_options a full-program certificate depends on (emission, choice modes, shift, scratch budget)
MODEL_OPTIONS = (
    "forest_height",
    "n_nodes",
    "batch_size",
    "rounds",
    "values_only",
    "const_choice",
    "select_choice",
    "valu_shift",
    "enable_valu_shift",
    "enable_vbroadcast_elimination",
    "greedy_split_shift",
    "tree_reduce_max_depth",
    "cached_select",
    "index_form",
    "merge_hash_stages",
    "emission_plan",
    "transform",
    *ADDRESS_REWRITE_DEFAULTS,
    "scratch_size",
    "scratch_model",
    "enable_cse_groups",
)


MATERIALISABLE = {"select_choice": ("vselect", "fma"), "const_choice": ("load", "add_imm")}


def _keep_materialisable(cert, inst):
    """Drop the proved restrictions the CP-SAT model cannot be given (its ``choice_restrictions``
    constrain SelectChoice and load/add_imm ConstChoice literals): they stay proved facts in ``not_materialised`` and are
    imposed on nothing, never reach Rust as an error."""
    restr = cert.get("restrictions") or {}
    if not restr:
        return
    cohort = {s["id"]: s["cohort_key"] for s in inst["sites"]}
    ok = lambda site, enc: enc in MATERIALISABLE.get(cohort.get(site), ())  # noqa: E731
    kept = dict(restr)
    dropped = {}
    fix = {s: [e for e in encs if ok(s, e)] for s, encs in restr.get("fix_not", {}).items()}
    lost = {s: [e for e in encs if not ok(s, e)] for s, encs in restr.get("fix_not", {}).items()}
    if "fix_not" in restr:
        kept["fix_not"] = {s: e for s, e in fix.items() if e}
        if any(lost.values()):
            dropped["fix_not"] = {s: e for s, e in lost.items() if e}
    rows = restr.get("count_rows", [])
    keep_rows = [r for r in rows if all(ok(s, r["enc"]) for s in r["sites"])]
    if "count_rows" in restr:
        kept["count_rows"] = keep_rows
        if len(keep_rows) != len(rows):
            dropped["count_rows"] = [r for r in rows if r not in keep_rows]
    if dropped:
        cert["not_materialised"] = dropped
        cert["restrictions"] = {k: v for k, v in kept.items() if v}


def stage1(sched, time_limit=10.0, det_time=5.0, forms=("load", "add_imm")):
    """Certificate for a scheduler output JSON (dict). Raises ``from_ssa.CutRefused``."""
    total = max(o["cycle"] for o in sched["ssa_ops"]) + 1
    inst, source, rep = from_ssa.cut(sched, 0, total, name="program", target="scheduler", forms=forms)
    cert = bounds.derive(
        inst,
        time_limit=time_limit,
        det_time=det_time,
        schedule=source,
        schedule_source="replayed greedy incumbent of this build",
    )
    _keep_materialisable(cert, inst)
    cert["scope"] = (
        "SCOPED: the scheduler's CP-SAT model of this emission (SSA ids of git_sha "
        f"{sched.get('git_sha')}, these run options), SelectChoice/ConstChoice forms as listed in "
        "the instance; cutoff makespan <= U of the replayed incumbent; no window, no pins"
    )
    cert["program"] = dict(
        ops=rep["ops"],
        choice_sites=rep["choice_sites"],
        source_makespan=rep["source_makespan"],
        kinds={str(o["id"]): o["opcode"] for o in sched["ssa_ops"] if str(o["id"]) in rep["choice_sites"]},
    )
    opts = sched.get("run_options") or {}
    # the model options the certificate is about; a consumer must refuse a build that differs
    cert["model_options"] = {k: opts.get(k, ADDRESS_REWRITE_DEFAULTS.get(k)) for k in MODEL_OPTIONS}
    cert["git_sha"] = sched.get("git_sha")
    if cert["U"] is not None:
        bounds.check_contains(cert, source["encoding"])
    return cert


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("scheduler_json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--time-limit", type=float, default=10.0)
    ap.add_argument("--det-time", type=float, default=5.0)
    ap.add_argument(
        "--const-forms",
        default="load,add_imm",
        help="ConstChoice encodings described in the instance; `alu` adds the emitter's ALU "
        "derivations (const_forms.py), which lets a free --const-choice be certified",
    )
    a = ap.parse_args(argv)
    with open(a.scheduler_json) as f:
        sched = json.load(f)
    try:
        cert = stage1(sched, a.time_limit, a.det_time, tuple(a.const_forms.split(",")))
    except from_ssa.CutRefused as exc:
        print(f"count bounds: program refused, nothing imposed: {exc}")
        with open(a.out, "w") as f:
            json.dump({"refused": str(exc), "restrictions": {}}, f, indent=1)
        return 2
    with open(a.out, "w") as f:
        json.dump(cert, f, indent=1, default=str)
    print(
        f"count bounds: U={cert['U']} ({cert['U_source']}), {len(cert['program']['choice_sites'])} choice sites, "
        f"{len(cert['endpoints'])} targets, restrictions {json.dumps(cert['restrictions'])}"
        + (f", CONTRADICTION: {cert['contradiction']}" if "contradiction" in cert else "")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
