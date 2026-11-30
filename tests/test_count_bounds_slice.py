"""Acceptance of the compiler slice: generate_ssa_kernel.py --count-bounds end to end.

incumbent (greedy, replayed) -> Stage 1 certificate -> restrictions in the scheduler's CP-SAT ->
materialisation (lowering, address assignment) -> replay (kernel dataflow proof, simulator).

Instance: 2 rounds, batch 16, --const-choice load (ConstChoice fixed: the scheduler's free
ConstChoice has an ALU-derived form that Stage 1 does not describe), SelectChoice free.
Scope of "optimal": the scheduler's CP-SAT model for these options with --cpsat-greedy-alap-slack
none, solved to a proved optimum (lb_cycles == total_cycles). The exhaustive check forces every
SelectChoice assignment through the same model (fix_not restrictions) and solves each to optimality.
Deep tier: about ten CP-SAT solves of a few seconds each.
"""
from __future__ import annotations

import itertools
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMMON = ["--rounds", "2", "--batch-size", "16", "--const-choice", "load", "--cpsat-workers", "1",
          "--cpsat-greedy-alap-slack", "none", "--cpsat-time-limit", "600", "--cpsat-deterministic-time", "500",
          "-q"]


def build(tmp, tag, extra):
    out, kern = tmp / f"{tag}.json", tmp / f"{tag}_kernel.json"
    r = subprocess.run([sys.executable, str(ROOT / "generate_ssa_kernel.py"), *COMMON, *extra,
                        "--output-json", str(out), "--save-kernel", str(kern)],
                       cwd=ROOT, capture_output=True, text=True, timeout=1800)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    assert "PROVED" in r.stdout and "PASSED" in r.stdout, "replay (dataflow proof and simulator) must pass"
    d = json.loads(out.read_text())
    assert d["lb_cycles"] == d["total_cycles"], f"{tag}: not solved to a proved optimum"
    return d, r.stdout


def selection(d):
    sites = sorted(str(o["id"]) for o in d["ssa_ops"] if o["opcode"] == "select_choice")
    lowered = {str(lo["from_select_choice"]): lo["opcode"] for lo in d["ops"] if "from_select_choice" in lo}
    return {s: ("vselect" if lowered[s] == "vselect" else "fma") for s in sites}


@pytest.mark.deep
def test_count_bounds_slice_is_optimal_within_scope_and_replays(tmp_path):
    d, out = build(tmp_path, "slice", ["--count-bounds"])
    cert = json.loads((tmp_path / "slice.count_bounds.json").read_text())
    assert "refused" not in cert and "contradiction" not in cert
    recorded = d["run_options"]["cpsat_tuning"]["choice_restrictions"]
    assert recorded["scope"].startswith("SCOPED") and cert["instance_sha256"] in recorded["scope"]
    assert recorded.get("fix_not", {}) == cert["restrictions"].get("fix_not", {})
    chosen = selection(d)
    sites = sorted(chosen)
    assert sites and sites == sorted(cert["program"]["choice_sites"])

    # exhaustive: every SelectChoice assignment, forced through the same model, solved to optimality
    value = {}
    for combo in itertools.product(("vselect", "fma"), repeat=len(sites)):
        forced = dict(zip(sites, combo))
        path = tmp_path / ("force_" + "_".join(combo) + ".json")
        path.write_text(json.dumps({"fix_not": {s: [e for e in ("vselect", "fma") if e != f]
                                                for s, f in forced.items()}}))
        df, _ = build(tmp_path, "force_" + "_".join(combo), ["--choice-restrictions", str(path)])
        assert selection(df) == forced
        value[combo] = df["total_cycles"]
    best = min(value.values())
    optimal = {c for c, v in value.items() if v == best}
    print(f"\nMEASURED 2 rounds / batch 16: U={cert['U']}, restrictions {cert['restrictions']}, "
          f"slice {d['total_cycles']} cycles, per assignment {value}")
    assert d["total_cycles"] == best
    assert tuple(chosen[s] for s in sites) in optimal
    # the restrictions keep every optimal assignment (ties included)
    restr = cert["restrictions"]
    for combo in optimal:
        enc = dict(zip(sites, combo))
        assert all(enc[s] not in xs for s, xs in restr.get("fix_not", {}).items())
        for row in restr.get("count_rows", []):
            k = sum(1 for s in row["sites"] if enc.get(s) == row["enc"])
            assert row["lo"] <= k <= row["hi"]


@pytest.mark.deep
def test_restriction_on_a_non_select_site_is_an_error(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"fix_not": {"0": ["fma"]}}))  # op 0 is not a SelectChoice
    r = subprocess.run([sys.executable, str(ROOT / "generate_ssa_kernel.py"), *COMMON, "--choice-restrictions",
                        str(path), "--output-json", str(tmp_path / "o.json"), "--save-kernel", str(tmp_path / "k.json")],
                       cwd=ROOT, capture_output=True, text=True, timeout=1800)
    assert r.returncode != 0 and "not a SelectChoice op" in (r.stdout + r.stderr)
