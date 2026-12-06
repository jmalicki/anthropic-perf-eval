"""Acceptance of the compiler slice: generate_ssa_kernel.py --count-bounds end to end.

incumbent (greedy, replayed) -> Stage 1 certificate -> restrictions in the scheduler's CP-SAT ->
materialisation (lowering, address assignment) -> replay (kernel dataflow proof, simulator).

Instance: 2 rounds, batch 16, --const-choice load (ConstChoice fixed: the scheduler's free
ConstChoice has an ALU-derived form that Stage 1 does not describe), --valu-shift valu (v1 does not
relax per-lane shift timing), --cpsat-symmetry-rows none (declared ordering rows are not invariant
under per-site restrictions), SelectChoice free.

Which oracle established what: the forced-assignment enumeration below runs the SAME Rust CP-SAT
model (it checks the restrictions against the Stage 2 model, the scope of "optimal"); p-lane's
independent time-indexed oracle (solver/count_bounds/oracle.py, research/acceptance-harness) checks
the count_bounds instances separately. The replayed greedy incumbent uses overflow to VALU,
wavefront priority, tail-first loads, and no round barriers.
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

from solver.count_bounds.producers import force_vector

ROOT = Path(__file__).resolve().parent.parent
COMMON = [
    "--rounds",
    "2",
    "--batch-size",
    "16",
    "--const-choice",
    "load",
    "--valu-shift",
    "valu",
    "--cpsat-symmetry-rows",
    "none",
    "--cpsat-workers",
    "1",
    "--cpsat-greedy-alap-slack",
    "none",
    "--cpsat-time-limit",
    "600",
    "--cpsat-deterministic-time",
    "500",
    "-q",
]
INCUMBENT_POLICY = [
    "--greedy-select-overflow",
    "valu",
    "--greedy-barriers",
    "none",
    "--greedy-priority",
    "wavefront",
    "--greedy-load-priority",
    "tail",
]


def build(tmp, tag, extra):
    out, kern = tmp / f"{tag}.json", tmp / f"{tag}_kernel.json"
    r = subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            *COMMON,
            *extra,
            "--output-json",
            str(out),
            "--save-kernel",
            str(kern),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    assert "PROVED" in r.stdout and "PASSED" in r.stdout, "replay (dataflow proof and simulator) must pass"
    d = json.loads(out.read_text())
    assert d["lb_cycles"] == d["total_cycles"], f"{tag}: not solved to a proved optimum"
    return d, r.stdout


def selection(d):
    sites = sorted(str(o["id"]) for o in d["ssa_ops"] if o["opcode"] == "select_choice")
    lowered = {str(lo["from_select_choice"]): lo["opcode"] for lo in d["ops"] if "from_select_choice" in lo}
    return {s: ("vselect" if lowered[s] == "vselect" else "fma") for s in sites}


def test_saved_count_bounds_certificate_requires_fresh_derivation(tmp_path):
    path = tmp_path / "saved_certificate.json"
    path.write_text(
        json.dumps(
            {
                "instance_sha256": "previous-emission",
                "model_options": {"select_choice": "optimize"},
                "restrictions": {"fix_not": {"123": ["fma"]}},
            }
        )
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / "generate_ssa_kernel.py"), *COMMON, "--choice-restrictions", str(path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 2
    assert "saved count-bounds certificates cannot be verified against this emission" in result.stderr


@pytest.mark.parametrize("rounds,batch,require_alu", [(1, 8, False), (3, 16, True)])
def test_constant_restrictions_materialise_and_replay(tmp_path, rounds, batch, require_alu):
    common = [
        sys.executable,
        str(ROOT / "generate_ssa_kernel.py"),
        "--rounds",
        str(rounds),
        "--batch-size",
        str(batch),
        "--cpsat-symmetry-rows",
        "none",
        "-q",
    ]
    baseline = tmp_path / "greedy.json"
    subprocess.run(
        [*common, "--use-greedy", "--output-json", str(baseline)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    d = json.loads(baseline.read_text())
    sites = [
        str(o["id"])
        for o in d["ssa_ops"]
        if o["opcode"] == "const_choice" and (not require_alu or len(o.get("const_encodings", [])) > 2)
    ]
    assert len(sites) >= 2
    restrictions = tmp_path / "restrictions.json"
    restrictions.write_text(
        json.dumps(
            {
                "fix_not": {sites[0]: ["load"]},
                "count_rows": [
                    {"sites": [sites[0]], "enc": "add_imm", "lo": 1, "hi": 1},
                    {"sites": [sites[1]], "enc": "load", "lo": 1, "hi": 1},
                ],
            }
        )
    )
    output = tmp_path / "solved.json"
    r = subprocess.run(
        [
            *common,
            "--cpsat-time-limit",
            "10",
            "--cpsat-workers",
            "1",
            "--choice-restrictions",
            str(restrictions),
            "--output-json",
            str(output),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "PROVED" in r.stdout and "PASSED" in r.stdout
    solved = json.loads(output.read_text())
    lowered = {str(o["from_const_choice"]): o["opcode"] for o in solved["ops"] if "from_const_choice" in o}
    assert lowered[sites[0]] == "add_imm" and lowered[sites[1]] == "const"


@pytest.mark.deep
@pytest.mark.timeout(1800)
def test_count_bounds_slice_is_optimal_within_scope_and_replays(tmp_path):
    d, out = build(tmp_path, "slice", [*INCUMBENT_POLICY, "--count-bounds"])
    cert = json.loads((tmp_path / "slice.count_bounds.json").read_text())
    incumbent = json.loads((tmp_path / "slice.count_bounds_incumbent.json").read_text())
    assert "refused" not in cert and "contradiction" not in cert
    assert cert["U"] == max(op["cycle"] for op in incumbent["ssa_ops"]) + 1
    assert "replayed greedy incumbent" in cert["U_source"]
    assert cert["restrictions"]["count_rows"]
    recorded = d["run_options"]["cpsat_tuning"]["choice_restrictions"]
    assert recorded["scope"].startswith("SCOPED") and cert["instance_sha256"] in recorded["scope"]
    assert recorded.get("fix_not", {}) == cert["restrictions"].get("fix_not", {})
    assert recorded["count_rows"] == cert["restrictions"]["count_rows"]
    chosen = selection(d)
    sites = sorted(chosen)
    assert sites and sites == sorted(cert["program"]["choice_sites"])

    # exhaustive: every SelectChoice assignment, forced through the same model, solved to optimality
    value = {}
    for combo in itertools.product(("vselect", "fma"), repeat=len(sites)):
        forced = dict(zip(sites, combo))
        path = tmp_path / ("force_" + "_".join(combo) + ".json")
        restr = force_vector({s: "select_choice" for s in sites}, forced)
        restr.pop("scope")
        path.write_text(json.dumps(restr))
        df, _ = build(tmp_path, "force_" + "_".join(combo), [*INCUMBENT_POLICY, "--choice-restrictions", str(path)])
        assert selection(df) == forced
        value[combo] = df["total_cycles"]
    best = min(value.values())
    optimal = {c for c, v in value.items() if v == best}
    print(
        f"\nMEASURED 2 rounds / batch 16: U={cert['U']}, restrictions {cert['restrictions']}, "
        f"slice {d['total_cycles']} cycles, per assignment {value}"
    )
    assert d["total_cycles"] == best
    assert tuple(chosen[s] for s in sites) in optimal
    assert len(optimal) > 1
    # Every assignment feasible at the cutoff survives, and the restrictions exclude at least one.
    restr = cert["restrictions"]
    removed = set()
    for combo in value:
        enc = dict(zip(sites, combo))
        if any(enc[s] in xs for s, xs in restr.get("fix_not", {}).items()):
            removed.add(combo)
        for row in restr.get("count_rows", []):
            k = sum(1 for s in row["sites"] if enc.get(s) == row["enc"])
            if not row["lo"] <= k <= row["hi"]:
                removed.add(combo)
    assert removed
    assert best <= cert["U"]
    assert all(value[combo] > cert["U"] for combo in removed)


@pytest.mark.deep
def test_restriction_on_a_non_select_site_is_an_error(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"fix_not": {"0": ["fma"]}}))  # op 0 is not a SelectChoice
    r = subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            *COMMON,
            "--choice-restrictions",
            str(path),
            "--output-json",
            str(tmp_path / "o.json"),
            "--save-kernel",
            str(tmp_path / "k.json"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    assert r.returncode != 0 and "not a SelectChoice op" in (r.stdout + r.stderr)


def drop(args, flag):
    """``args`` without ``flag`` and its value."""
    i = args.index(flag)
    return args[:i] + args[i + 2 :]


def kernel(tmp, tag, extra, common=COMMON):
    out, kern = tmp / f"{tag}.json", tmp / f"{tag}_kernel.json"
    r = subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            *common,
            *extra,
            "--output-json",
            str(out),
            "--save-kernel",
            str(kern),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    return json.loads(kern.read_text())["instrs"], r.stdout


@pytest.mark.deep
def test_fail_open_refused_cut_gives_the_default_kernel(tmp_path):
    """V6/V7: with VALU shifting on, the whole-program cut is refused; --count-bounds then builds
    exactly the default kernel. An empty restriction file also builds the default kernel."""
    common = drop(COMMON, "--valu-shift")
    default, _ = kernel(tmp_path, "default", [], common)
    refused, out = kernel(tmp_path, "refused", ["--count-bounds"], common)
    assert "refused" in out and refused == default
    empty = tmp_path / "empty.json"
    empty.write_text("{}")
    same, _ = kernel(tmp_path, "empty", ["--choice-restrictions", str(empty)], common)
    assert same == default


@pytest.mark.deep
def test_declared_symmetry_rows_with_restrictions_are_refused(tmp_path):
    path = tmp_path / "r.json"
    path.write_text(json.dumps({"fix_not": {"123": ["fma"]}}))
    common = drop(COMMON, "--cpsat-symmetry-rows")
    r = subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            *common,
            "--cpsat-symmetry-rows",
            "declared",
            "--choice-restrictions",
            str(path),
            "--output-json",
            str(tmp_path / "o.json"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert r.returncode != 0 and "symmetry-rows none" in (r.stdout + r.stderr)
