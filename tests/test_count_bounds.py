"""solver.count_bounds: proved count bounds at a feasible cutoff U keep every optimal encoding vector.

For each instance and each way of getting U, the unrestricted exact Stage 2 and the reduced one
(proved restrictions folded in) must have the same optimum and the same SET of optimal encoding
vectors, enumerated exhaustively with a validated schedule for each vector. The ported oracle sets
(an independent model) are checked where they exist. Fail-open tests: an endpoint that is not
OPTIMAL, or a missing U, restricts nothing. CP-SAT runs with 1 worker; the iso4 enumeration (about
6 s) is deep, everything else takes well under a second per case.
"""
from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from solver.count_bounds import bounds, fold, from_ssa, stage2
from solver.count_bounds.__main__ import SIZE_KEYS, compare
from solver.count_bounds.instance import INSTANCE_DIR, load
from solver.count_bounds.upper import greedy_schedule
from solver.count_bounds.validate import validate


ROOT = Path(__file__).resolve().parent.parent


def inst(name):
    return load(INSTANCE_DIR / f"{name}.json")


def oracle(name):
    path = INSTANCE_DIR / f"{name}.oracle_optima.json"
    return json.loads(path.read_text()) if path.exists() else None


def key(vec):
    return tuple(sorted((str(k), v) for k, v in vec.items()))


def report(name, cert, cmp):
    sz = cmp["sizes"]
    print(f"\nMEASURED {name} (sha256 {cert['instance_sha256'][:12]}), U={cert['U']} [{cert['U_source']}]")
    print(f"  restrictions {json.dumps(cert['restrictions'])}")
    for side in ("unrestricted", "reduced"):
        print(f"  {side:12s} " + " ".join(f"{k}={sz[side][k]}" for k in SIZE_KEYS))
    print(f"  optimum {cmp['optimum']}, optimal encoding vectors {cmp['optimal_vectors']}")


# (instance, U method, expected restrictions). Expectations are what the bounds must prove on these
# instances (they document the cases), not inputs to the pipeline.
CASES = [
    pytest.param("synth_open", "greedy", {}, id="synth_open-greedy-nothing-proved"),
    pytest.param("synth_quota", "greedy", {}, id="synth_quota-greedy-U-above-optimum-nothing-proved"),
    pytest.param("synth_quota", "exact", {"count_rows": [("n[S][f]", 1, 2), ("n[S][v]", 1, 2)]},
                 id="synth_quota-exact-cohort-quota"),
    pytest.param("adv_correlated", "greedy-then-exact", {"count_rows": [("n[*][f]", 2, 2), ("n[*][v]", 2, 2)]},
                 id="adv_correlated-joint-count"),
    pytest.param("iso4", "greedy", {"fix_not": {"1990": ["a", "c"]}}, id="iso4-greedy-forced-site",
                 marks=pytest.mark.deep),
    pytest.param("iso4", "exact", {"fix_not": {"1990": ["a", "c"]}}, id="iso4-exact-forced-site",
                 marks=pytest.mark.deep),
]


def summary(restr):
    out = {}
    if "fix_not" in restr:
        out["fix_not"] = restr["fix_not"]
    if "count_rows" in restr:
        out["count_rows"] = sorted((r["name"], r["lo"], r["hi"]) for r in restr["count_rows"])
    return out


@pytest.mark.parametrize("name,upper,expected", CASES)
def test_reduced_stage2_keeps_every_optimal_encoding(name, upper, expected):
    instance = inst(name)
    cert = bounds.derive(instance, upper)
    assert cert["U"] is not None
    assert summary(cert["restrictions"]) == expected
    cmp = compare(instance, cert)
    report(name, cert, cmp)
    opt_u, opt_r = cmp["optimum"]
    assert opt_u == opt_r <= cert["U"]
    assert cmp["same_set"], "reduced model lost or gained an optimal encoding vector"
    orc = oracle(name)
    if orc is not None:  # independent model
        assert orc["closed"] and orc["optimum"] == opt_u
        assert {key(v) for v in orc["optimal_assignments"]} == {key(v) for v in cmp["vectors_unrestricted"]}
    if cert["restrictions"]:
        sz = cmp["sizes"]
        assert sz["reduced"]["encoding_literals"] <= sz["unrestricted"]["encoding_literals"]


def test_iso4_forced_site_matches_oracle_without_enumeration():
    """Shallow companion of the deep iso4 cases: bounds and one reduced solve, oracle containment."""
    instance = inst("iso4")
    cert = bounds.derive(instance, "greedy")
    assert cert["U"] == 43 and cert["restrictions"] == {"fix_not": {"1990": ["a", "c"]}}
    orc = oracle("iso4")
    excluded = {(s, a) for s, xs in cert["restrictions"]["fix_not"].items() for a in xs}
    assert all((s, a) not in excluded for v in orc["optimal_assignments"] for s, a in v.items())
    fi, fb, rep = fold.fold(instance, cert["restrictions"])
    r = stage2.solve(fi, fb, fold_singletons=True, check_inst=instance, time_limit=30)
    assert r["status"] == "OPTIMAL" and r["value"] == orc["optimum"] and r["validation"]["ok"]
    print(f"\nMEASURED iso4 reduced sizes: {r['sizes']}; folded {rep['folded_sites']} site(s), "
          f"alternatives {rep['alts_before']} -> {rep['alts_after']}")


# ---------------------------------------------------------------------------------------------
# Fail open
# ---------------------------------------------------------------------------------------------
def fake_endpoint(status, value=None, only=None):
    def ep(model, expr, sense, time_limit, det_time):
        if only is None or only(str(expr)):
            return status, value
        return bounds.cpsat_endpoint(model, expr, sense, time_limit, det_time)
    return ep


@pytest.mark.parametrize("status,value", [("UNKNOWN", None), ("FEASIBLE", 0), ("FEASIBLE", 1),
                                          ("MODEL_INVALID", None)])
def test_unproved_endpoints_restrict_nothing(status, value):
    for name in ("adv_correlated", "synth_quota"):
        cert = bounds.derive(inst(name), "exact", endpoint=fake_endpoint(status, value))
        assert cert["restrictions"] == {}
        assert all(r[s]["proved"] is None for r in cert["endpoints"].values() for s in ("min", "max"))


def test_unknown_on_one_site_leaves_that_site_open():
    """iso4: if every endpoint mentioning site 1990 times out, 1990 keeps all three encodings."""
    cert = bounds.derive(inst("iso4"), "greedy", endpoint=fake_endpoint("UNKNOWN", only=lambda e: "1990" in e))
    assert "1990" not in cert["restrictions"].get("fix_not", {})
    assert cert["endpoints"]["x[1990][b]"]["min"]["proved"] is None


def test_real_timeout_restricts_only_from_optimal_endpoints():
    cert = bounds.derive(inst("iso4"), "greedy", det_time=1e-9)
    for sid, encs in cert["restrictions"].get("fix_not", {}).items():
        for a in encs:
            rmax = cert["endpoints"][f"x[{sid}][{a}]"]["max"]
            others = [cert["endpoints"][f"x[{sid}][{b}]"]["min"] for b in "abc" if b != a]
            assert (rmax["status"] == "OPTIMAL" and rmax["proved"] == 0) or \
                any(o["status"] == "OPTIMAL" and o["proved"] == 1 for o in others)


def test_no_upper_bound_restricts_nothing():
    # adv_correlated: the shortest-path greedy picks FLOW everywhere and misses the store deadlines
    instance = inst("adv_correlated")
    assert greedy_schedule(instance) is None or not validate(instance, greedy_schedule(instance))["ok"]
    cert = bounds.derive(instance, "greedy")
    assert cert["U"] is None and cert["restrictions"] == {} and cert["endpoints"] == {}


def test_infeasible_relaxation_is_reported_and_restricts_nothing(capsys):
    cert = bounds.derive(inst("adv_correlated"), "exact", endpoint=fake_endpoint("INFEASIBLE", only=lambda e: "Y0" in e))
    assert "contradiction" in cert and cert["restrictions"] == {}
    assert "WARNING" in capsys.readouterr().err


def test_endpoint_exception_restricts_nothing():
    def boom(*args):
        raise RuntimeError("solver crashed")
    cert = bounds.derive(inst("synth_quota"), "exact", endpoint=boom)
    assert cert["restrictions"] == {}
    assert all(r["min"]["status"].startswith("ERROR") for r in cert["endpoints"].values())


def test_fail_open_reduced_model_equals_unrestricted():
    """No proof: the folded instance builds the same Stage 2 model as the original."""
    for name in ("adv_correlated", "iso4"):
        instance = inst(name)
        cert = bounds.derive(instance, "greedy-then-exact", endpoint=fake_endpoint("UNKNOWN"))
        fi, fb, _ = fold.fold(instance, cert["restrictions"])
        a = stage2.build(instance, fold_singletons=True).sizes
        b = stage2.build(fi, fb, fold_singletons=True).sizes
        assert a == b, (name, a, b)


# ---------------------------------------------------------------------------------------------
# The validator is not vacuous
# ---------------------------------------------------------------------------------------------
def test_validator_rejects_broken_schedules():
    instance = inst("iso4")
    good = greedy_schedule(instance)
    assert validate(instance, good)["ok"]
    name = next(n for n in good["ops"] if n.endswith(".r.ld0"))
    bad = copy.deepcopy(good)
    bad["ops"][name]["cycle"] = 0  # before its address is written
    assert not validate(instance, bad)["ok"]
    bad = copy.deepcopy(good)
    bad["addrs"] = {k: 0 for k in bad["addrs"]}
    assert not validate(instance, bad)["ok"]
    bad = copy.deepcopy(good)
    bad["encoding"]["1939"] = "z"
    assert not validate(instance, bad)["ok"]


def test_cli_bounds_writes_certificate(tmp_path):
    from solver.count_bounds.__main__ import main
    out = tmp_path / "cert.json"
    assert main(["bounds", str(INSTANCE_DIR / "adv_correlated.json"), "--out", str(out)]) == 0
    cert = json.loads(out.read_text())
    assert cert["U"] == 3 and cert["instance_sha256"] == inst("adv_correlated")["_sha256"]
    assert summary(cert["restrictions"]) == {"count_rows": [("n[*][f]", 2, 2), ("n[*][v]", 2, 2)]}


# ---------------------------------------------------------------------------------------------
# Instances cut from the compiler's own output (from-ssa)
# ---------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def kernel_2r16(tmp_path_factory):
    """Greedy schedule of the 2-round, batch-16 kernel from the generator CLI (a few seconds). A
    subprocess: scheduler_rs and the OR-Tools Python package cannot share one process."""
    path = tmp_path_factory.mktemp("from_ssa") / "sched.json"
    subprocess.run([sys.executable, str(ROOT / "generate_ssa_kernel.py"), "--rounds", "2", "--batch-size", "16",
                    "--use-greedy", "-q", "--output-json", str(path), "--save-kernel", str(path.with_name("k.json"))],
                   cwd=ROOT, check=True, capture_output=True, timeout=300)
    return json.loads(path.read_text())


def windows(d):
    """Windows found by the matcher: the first cycles with ConstChoices, and around the first
    SelectChoice. No cycle numbers are fixed in the test."""
    cyc = {opc: min(o["cycle"] for o in d["ssa_ops"] if o["opcode"] == opc) for opc in from_ssa.CHOICES}
    c, s = cyc["const_choice"], cyc["select_choice"]
    return [(c, c + 3), (c + 1, c + 3), (s - 1, s + 3)]


@pytest.mark.parametrize("upper", ["source", "greedy-then-exact"])
def test_from_ssa_windows_keep_every_optimal_encoding(kernel_2r16, upper):
    proved_any = False
    for t0, t1 in windows(kernel_2r16):
        instance, source, rep = from_ssa.cut(kernel_2r16, t0, t1)
        expected = {str(o["id"]) for o in kernel_2r16["ssa_ops"]
                    if o["opcode"] in from_ssa.CHOICES and t0 <= o["cycle"] < t1}
        assert set(rep["choice_sites"]) == expected and expected
        # the cut keeps its own source placement (the PPD instance-cut defect)
        assert validate(instance, source, source["makespan"])["ok"]
        if upper == "source":
            cert = bounds.derive(instance, schedule=source, schedule_source="source window placement")
        else:
            cert = bounds.derive(instance, upper)
        assert cert["U"] is not None
        if source["makespan"] <= cert["U"]:
            bounds.check_contains(cert, source["encoding"])
        cmp = compare(instance, cert)
        report(f"{instance['name']} (2 rounds, batch 16, greedy source)", cert, cmp)
        assert cmp["optimum"][0] == cmp["optimum"][1] <= cert["U"]
        assert cmp["same_set"]
        proved_any |= bool(cert["restrictions"])
    # MEASURED on this kernel: the ConstChoice windows compete for LOAD and FLOW slots, so some
    # count is proved; if emission changes and nothing is proved any more, revisit the windows.
    assert proved_any or upper != "source"


def test_from_ssa_refuses_a_cut_that_excludes_its_source(kernel_2r16):
    d = copy.deepcopy(kernel_2r16)
    t0, t1 = windows(d)[0]
    site = next(lo for lo in d["ops"] if lo.get("from_const_choice") is not None and lo["engine"] == "flow"
                and t0 <= lo["cycle"] < t1)
    d["ops"].append(dict(site, id=-7, from_const_choice=None))  # a foreign FLOW slot in the same cycle
    with pytest.raises(from_ssa.CutRefused, match="not feasible"):
        from_ssa.cut(d, t0, t1)


def test_from_ssa_refuses_alu_derived_constants(kernel_2r16):
    d = copy.deepcopy(kernel_2r16)
    t0, t1 = windows(d)[0]
    lo = next(lo for lo in d["ops"] if lo.get("from_const_choice") is not None and t0 <= lo["cycle"] < t1)
    lo.update(engine="alu", opcode="+")
    with pytest.raises(from_ssa.CutRefused, match="ALU-derived"):
        from_ssa.cut(d, t0, t1)
