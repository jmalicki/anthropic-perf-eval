"""Cases for solver.count_bounds, run in a child process by tests/test_count_bounds.py.

They import the pip OR-Tools package, which cannot share a process with scheduler_rs (importing
both segfaults), so this file is not collected by the main suite (its name is not test_*.py).

solver.count_bounds: proved count bounds at a feasible cutoff U keep every optimal encoding vector.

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

from solver.count_bounds import bounds, fold, from_ssa, oracle as fixed_oracle, replay, stage2
from solver.count_bounds.__main__ import SIZE_KEYS, compare
from solver.count_bounds.instance import INSTANCE_DIR, check_format, load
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
    pytest.param("synth_quota", "exact", {"count_rows": [("n[S][f]", 1, 2)]}, id="synth_quota-exact-cohort-quota"),
    pytest.param(
        "adv_correlated", "greedy-then-exact", {"count_rows": [("n[*][f]", 2, 2)]}, id="adv_correlated-joint-count"
    ),
    # cb-review adversarial regressions: a cohort-granularity setup charge would lose the unique optimum;
    # a strict cutoff (M < U) would drop P.a, whose static path equals U = optimum
    pytest.param("adv_setup_cohort", "exact", {"fix_not": {"s1": ["a"], "s2": ["b"]}}, id="adv_setup_cohort"),
    pytest.param("adv_tie_at_U", "exact", {"fix_not": {"Q": ["b"]}}, id="adv_tie_at_U-keeps-tied-path"),
    pytest.param(
        "iso4", "greedy", {"fix_not": {"1990": ["a", "c"]}}, id="iso4-greedy-forced-site", marks=pytest.mark.deep
    ),
    pytest.param(
        "iso4", "exact", {"fix_not": {"1990": ["a", "c"]}}, id="iso4-exact-forced-site", marks=pytest.mark.deep
    ),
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


def test_rich_fold_preserves_ties_metadata_and_advisory_hints():
    source = inst("adv_tie_at_U")
    for site in source["sites"]:
        site.update(eligible=list(site["alts"]), baseline="b", ext={"producer_site": site["id"]})
    source["_source_schedule"] = stage2.solve(source, {"fix": {"Q": "b"}})["schedule"]
    original = copy.deepcopy(source)
    check_format(source)
    cert = bounds.derive(source, "exact")
    assert cert["restrictions"] == {"fix_not": {"Q": ["b"]}}
    reduced, branch, _ = fold.fold(source, cert["restrictions"])
    check_format(reduced)
    assert source == original
    assert "_source_schedule" not in reduced
    p, q = reduced["sites"]
    assert p["eligible"] == ["a", "b"] and p["baseline"] == "b"
    assert q["eligible"] == ["a"] and "baseline" not in q
    assert q["ext"] == {"producer_site": "Q"}

    before = stage2.build(source, cert["restrictions"], cert["U"])
    after = stage2.build(reduced, branch, cert["U"], fold_singletons=True)

    def shape(model):
        return (len(model.model.proto.variables), len(model.model.proto.constraints), model.sizes["optional_intervals"])

    print(
        f"\nMEASURED annotated tie case (variables, constraints, optional intervals) {shape(before)} -> {shape(after)}"
    )
    assert all(new < old for new, old in zip(shape(after), shape(before)))
    assert stage2.add_choice_hints(after, {"Q": "b"}) == {}
    assert stage2.add_choice_hints(after, {"Q": "a", "P": "b"}) == {"P": "b"}
    assert len(after.model.proto.solution_hint.vars) == 1
    # Force the opposite of the hint: a warm-start candidate never constrains the search.
    after.model.Add(after.enc["P"]["a"] == 1)
    result = stage2.run(after, source)
    assert result["validation"]["ok"]
    assert result["schedule"]["encoding"] == {"P": "a", "Q": "a"}

    oracle = fixed_oracle.exhaustive(source)
    optimum, ties, _ = stage2.optimal_choice_set(reduced, branch, True, source)
    assert optimum == oracle["optimum"] == cert["U"]
    assert (
        {key(v) for v in ties}
        == {k for k, value in oracle["values"].items() if value is not None and value <= cert["U"]}
        == {(("P", "a"), ("Q", "a")), (("P", "b"), ("Q", "a"))}
    )

    unknown = bounds.derive(source, "exact", endpoint=fake_endpoint("UNKNOWN"))
    assert unknown["restrictions"] == {}
    undecided, undecided_branch, _ = fold.fold(source, unknown["restrictions"])
    undecided_model = stage2.build(undecided, undecided_branch)
    assert stage2.add_choice_hints(undecided_model, {"Q": "b"}) == {"Q": "b"}
    assert fixed_oracle.exhaustive(undecided)["values"] == oracle["values"]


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
    print(
        f"\nMEASURED iso4 reduced sizes: {r['sizes']}; folded {rep['folded_sites']} site(s), "
        f"alternatives {rep['alts_before']} -> {rep['alts_after']}"
    )


# ---------------------------------------------------------------------------------------------
# Fail open
# ---------------------------------------------------------------------------------------------
def fake_endpoint(status, value=None, only=None):
    def ep(model, expr, sense, time_limit, det_time):
        if only is None or only(str(expr)):
            return status, value
        return bounds.cpsat_endpoint(model, expr, sense, time_limit, det_time)

    return ep


@pytest.mark.parametrize("status,value", [("UNKNOWN", None), ("FEASIBLE", 0), ("FEASIBLE", 1), ("MODEL_INVALID", None)])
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
            assert (rmax["status"] == "OPTIMAL" and rmax["proved"] == 0) or any(
                o["status"] == "OPTIMAL" and o["proved"] == 1 for o in others
            )


def test_no_upper_bound_restricts_nothing():
    # adv_correlated: the shortest-path greedy picks FLOW everywhere and misses the store deadlines
    instance = inst("adv_correlated")
    assert greedy_schedule(instance) is None or not validate(instance, greedy_schedule(instance))["ok"]
    cert = bounds.derive(instance, "greedy")
    assert cert["U"] is None and cert["restrictions"] == {} and cert["endpoints"] == {}


def test_infeasible_relaxation_is_reported_and_restricts_nothing(capsys):
    cert = bounds.derive(
        inst("adv_correlated"), "exact", endpoint=fake_endpoint("INFEASIBLE", only=lambda e: "Y0" in e)
    )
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
    assert summary(cert["restrictions"]) == {"count_rows": [("n[*][f]", 2, 2)]}


# ---------------------------------------------------------------------------------------------
# Instances cut from the compiler's own output (from-ssa)
# ---------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def kernel_2r16(tmp_path_factory):
    """Greedy schedule of the 2-round, batch-16 kernel from the generator CLI (a few seconds). A
    subprocess: scheduler_rs and the OR-Tools Python package cannot share one process."""
    path = tmp_path_factory.mktemp("from_ssa") / "sched.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            "--rounds",
            "2",
            "--batch-size",
            "16",
            "--use-greedy",
            "-q",
            "--output-json",
            str(path),
            "--save-kernel",
            str(path.with_name("k.json")),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=300,
    )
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
        expected = {
            str(o["id"]) for o in kernel_2r16["ssa_ops"] if o["opcode"] in from_ssa.CHOICES and t0 <= o["cycle"] < t1
        }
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


def test_folded_compiler_choice_ids_match_materialized_ssa(kernel_2r16, tmp_path):
    # Exercise a fresh lowering of an encoding that differs from the source.
    t0, t1 = windows(kernel_2r16)[-1]
    original, incumbent, info = from_ssa.cut(kernel_2r16, t0, t1)
    choices = set(info["choice_sites"])
    assert choices
    for site in original["sites"]:
        site_id = str(site["id"])
        site.update(eligible=list(site["alts"]), baseline=incumbent["encoding"][site_id])
    (initial,) = {incumbent["encoding"][sid] for sid in choices}
    alternative = "fma" if initial == "vselect" else "vselect"
    reduced, branch, _ = fold.fold(original, {"fix": dict.fromkeys(choices, alternative)})
    result = stage2.solve(reduced, branch, fold_singletons=True, check_inst=original)
    assert result["validation"]["ok"]
    encoding = {sid: alt for sid, alt in result["schedule"]["encoding"].items() if sid in choices}
    assert encoding == dict.fromkeys(choices, alternative)

    sched = tmp_path / "materialized.json"
    kernel = tmp_path / "kernel.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            "--rounds",
            "2",
            "--batch-size",
            "16",
            "--use-greedy",
            "--select-choice",
            alternative,
            "-q",
            "--output-json",
            str(sched),
            "--save-kernel",
            str(kernel),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=300,
    )
    checked = replay.implements(sched, encoding, require_all=True, source=kernel_2r16)
    assert set(checked["checked"]) == choices and not checked["unchecked"]
    with pytest.raises(replay.ReplayFailure, match="kernel does not implement the selection"):
        replay.implements(kernel_2r16, encoding, require_all=True, source=kernel_2r16)


def test_from_ssa_refuses_a_cut_that_excludes_its_source(kernel_2r16):
    d = copy.deepcopy(kernel_2r16)
    t0, t1 = windows(d)[0]
    site = next(
        lo
        for lo in d["ops"]
        if lo.get("from_const_choice") is not None and lo["engine"] == "flow" and t0 <= lo["cycle"] < t1
    )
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


# ---------------------------------------------------------------------------------------------
# Model agreement (cb-review B2, N4)
# ---------------------------------------------------------------------------------------------
def shiftable_flow_instance():
    """cb-review repro: a flow op marked shiftable, read differently by Stage 1, Stage 2 and validate."""
    sites = [
        {
            "id": f"s{i}",
            "cohort_key": "C",
            "alts": {
                "a": {"ops": [{"id": "o", "engine": "flow", "shiftable": True, "preds": []}], "out": "o"},
                "b": {
                    "ops": [{"id": "o", "engine": "valu", "preds": []}, {"id": "o2", "engine": "valu", "preds": ["o"]}],
                    "out": "o2",
                },
            },
            "readers": [],
        }
        for i in range(3)
    ]
    return {
        "name": "adv_shiftable_flow",
        "resources": {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1},
        "scratch_words": 1536,
        "horizon": 10,
        "inputs": {},
        "setup": {},
        "sites": sites,
    }


def test_shiftable_is_only_defined_for_valu(tmp_path):
    with pytest.raises(ValueError, match="shiftable"):
        bounds.derive(shiftable_flow_instance(), "greedy")
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(shiftable_flow_instance()))
    with pytest.raises(ValueError, match="shiftable"):
        load(path)


def test_bounds_violated_by_the_U_schedule_restrict_nothing(capsys):
    """Self-check: an endpoint 'proving' max = 0 for everything excludes the U schedule itself."""
    cert = bounds.derive(inst("synth_quota"), "exact", endpoint=fake_endpoint("OPTIMAL", 0))
    assert "contradiction" in cert and "violates" in cert["contradiction"]
    assert cert["restrictions"] == {}
    assert "WARNING" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name", ["synth_open", "synth_quota", "adv_correlated", "adv_setup_cohort", "adv_tie_at_U", "iso4"]
)
def test_U_schedule_is_a_stage2_schedule(name):
    """N4: validate() is no more permissive than Stage 2: the encoding of the schedule that supplied U
    has a Stage 2 schedule of cost <= U, so U >= the Stage 2 optimum (premise of the theorem)."""
    from solver.count_bounds.upper import upper_bound

    instance = inst(name)
    ub = upper_bound(instance, "greedy-then-exact")
    r = stage2.solve(instance, {"fix": ub["schedule"]["encoding"]}, upper=ub["U"], time_limit=30)
    assert r["status"] in ("OPTIMAL", "FEASIBLE") and r["value"] <= ub["U"] and r["validation"]["ok"]


def test_window_certificate_is_scoped_and_pinned(kernel_2r16):
    t0, t1 = windows(kernel_2r16)[0]
    instance, source, _ = from_ssa.cut(kernel_2r16, t0, t1)
    cert = bounds.derive(instance, schedule=source, schedule_source="source window placement")
    assert cert["scope"].startswith(f"SCOPED to window [{t0}, {t1})") and "PINNED" in cert["scope"]


def test_cli_refused_window_imposes_nothing(kernel_2r16, tmp_path):
    from solver.count_bounds.__main__ import main

    d = copy.deepcopy(kernel_2r16)
    t0, t1 = windows(d)[0]
    lo = next(lo for lo in d["ops"] if lo.get("from_const_choice") is not None and t0 <= lo["cycle"] < t1)
    lo.update(engine="alu", opcode="+")
    src, out = tmp_path / "sched.json", tmp_path / "out.json"
    src.write_text(json.dumps(d))
    assert main(["bounds", str(src), "--window", f"{t0}:{t1}", "--out", str(out)]) == 2
    res = json.loads(out.read_text())
    assert res["restrictions"] == {} and "ALU-derived" in res["refused"]


def test_only_full_program_certificates_reach_the_scheduler():
    from solver.count_bounds.producers import force_vector, to_scheduler

    window = {"instance_sha256": "x", "scope": "SCOPED to window [0, 3) ... PINNED boundary", "restrictions": {}}
    with pytest.raises(ValueError, match="full-program"):
        to_scheduler(window)
    with pytest.raises(ValueError, match="refused"):
        to_scheduler({"refused": "why", "restrictions": {}})
    prog = {
        "instance_sha256": "x",
        "scope": "SCOPED: model",
        "U": 5,
        "U_source": "s",
        "program": {"kinds": {"7": "select_choice", "9": "const_choice"}},
        "restrictions": {"fix_not": {"7": ["fma"]}},
    }
    assert to_scheduler(prog)["fix_not"] == {"7": ["fma"]}
    assert to_scheduler(dict(prog, restrictions={"fix_not": {"9": ["load"]}}))["fix_not"] == {"9": ["load"]}
    with pytest.raises(ValueError, match="no materialisable encoding"):
        to_scheduler(dict(prog, restrictions={"fix_not": {"9": ["alu:add:1:2"]}}))
    assert force_vector({"7": "select_choice"}, {"7": "vselect"})["fix_not"] == {"7": ["fma"]}


def test_unknown_keys_are_rejected_at_every_level(tmp_path):
    base = json.loads((INSTANCE_DIR / "iso4.json").read_text())
    for path in (
        ("not_after",),
        ("sites", 0, "order"),
        ("sites", 0, "alts", "a", "lease"),
        ("sites", 0, "alts", "a", "ops", 0, "lat"),
        ("sites", 0, "readers", 0, "tail"),
        ("setup", "bcast3", "window"),
        ("inputs", "two", "lease"),
    ):
        bad = copy.deepcopy(base)
        node = bad
        for k in path[:-1]:
            node = node[k]
        node[path[-1]] = 1
        f = tmp_path / "bad.json"
        f.write_text(json.dumps(bad))
        with pytest.raises(ValueError, match="unknown"):
            load(f)


def test_offline_integer_projection_rounds_and_rejects_wrong_rows():
    from solver import row_proof

    rows = {"cut": ({"job": 3, "projected-out": 2}, 5), "lower": ({"projected-out": -1}, -1)}
    variables = {"job", "projected-out"}
    proof = {"schema": row_proof.SCHEMA, "terms": [["cut", 1], ["lower", 2]], "divisor": 3}
    assert row_proof.verify(rows, variables, proof, {"job": 1}) == 1
    for bad in (
        dict(proof, divisor=2),
        dict(proof, terms=[["cut", 1]]),
        dict(proof, terms=[["cut", 1], ["lower", -2]]),
        dict(proof, terms=[["unknown", 1]]),
    ):
        with pytest.raises(ValueError):
            row_proof.verify(rows, variables, bad, {"job": 1})
    with pytest.raises(ValueError, match="integer expression"):
        row_proof.verify(rows, {"projected-out"}, proof, {"job": 1})


def test_offline_transfer_keeps_ties_and_rejects_invalid_proof(tmp_path, monkeypatch):
    from solver.count_bounds import offline, oracle as fixed_oracle

    original = inst("adv_tie_at_U")
    witness = greedy_schedule(original)
    proof = offline.derive(original, witness)
    assessed = offline.assess(original, witness, proof)
    assert assessed == {"upper": 3, "lower_bound": 3, "restrictions": {"fix_not": {"Q": ["b"]}}}
    opts = fixed_oracle.exhaustive(original)
    eligible = {vec for vec, cost in opts["values"].items() if cost is not None and cost <= assessed["upper"]}
    reduced, remaining, _ = fold.fold(original, assessed["restrictions"])
    optimum, kept, _ = stage2.optimal_choice_set(reduced, remaining, True, original)
    assert optimum == opts["optimum"]
    assert {key(vec) for vec in kept} == eligible == {(("P", "a"), ("Q", "a")), (("P", "b"), ("Q", "a"))}

    # Replay a serialized proof into the normal folded Stage 2 command.
    def no_endpoint(*args, **kwargs):
        pytest.fail("offline proof reuse must never call an endpoint solver")

    monkeypatch.setattr(bounds, "derive", no_endpoint)
    from solver.count_bounds import stage1

    monkeypatch.setattr(stage1, "build", no_endpoint)
    certificate, output = tmp_path / "proof.json", tmp_path / "schedule.json"
    certificate.write_text(json.dumps(proof))
    from solver.count_bounds.__main__ import main

    assert (
        main(["solve", str(INSTANCE_DIR / "adv_tie_at_U.json"), "--proof-in", str(certificate), "--out", str(output)])
        == 0
    )
    assert json.loads(output.read_text())["solve"]["validation"]["ok"]

    incorrect = copy.deepcopy(proof)
    incorrect["excludes"][0][:2] = ["P", "a"]  # equal to U is still admissible
    with pytest.raises(ValueError, match="expected projection"):
        offline.verify(original, witness, incorrect)
    incorrect = copy.deepcopy(proof)
    incorrect["lower_proof"][0] = assessed["upper"]
    with pytest.raises(ValueError, match="below the feasible upper cutoff"):
        offline.verify(original, witness, incorrect)
    changed = copy.deepcopy(original)
    changed["resources"]["load"] += 1
    with pytest.raises(ValueError, match="another instance"):
        offline.verify(changed, witness, proof)
    incorrect_witness = copy.deepcopy(witness)
    incorrect_witness["ops"].pop(next(iter(incorrect_witness["ops"])))
    with pytest.raises(ValueError, match="feasible schedule"):
        offline.verify(original, incorrect_witness, proof)
    incorrect_witness = copy.deepcopy(witness)
    first = min(incorrect_witness["ops"].values(), key=lambda op: op["cycle"])
    first["cycle"] += 0.5
    with pytest.raises(ValueError, match="integer issue cycles"):
        offline.verify(original, incorrect_witness, proof)
    changed = copy.deepcopy(original)
    changed["sites"][0]["alts"]["a"]["ops"][0]["release"] = -1
    with pytest.raises(ValueError, match="nonnegative integer releases"):
        offline.verify(changed, witness, proof)


def test_offline_unproved_cut_is_unknown():
    from solver.count_bounds import offline

    original = inst("synth_quota")
    witness = greedy_schedule(original)
    proof = offline.derive(original, witness)
    assert offline.assess(original, witness, proof) == {"upper": 4, "lower_bound": None, "restrictions": {}}
    weak = offline.derive(original, witness, lower_horizon=2)
    assert offline.assess(original, witness, weak) == {"upper": 4, "lower_bound": 3, "restrictions": {}}


@pytest.mark.parametrize("rounds", [2, 3])
def test_offline_energy_proof_reused_across_compiler_workloads(rounds, tmp_path):
    from solver.count_bounds import offline

    sched = tmp_path / "scheduler.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            "--rounds",
            str(rounds),
            "--batch-size",
            "16",
            "--use-greedy",
            "-q",
            "--output-json",
            str(sched),
            "--save-kernel",
            str(tmp_path / "kernel.json"),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=300,
    )
    original, witness, info = from_ssa.cut(json.loads(sched.read_text()), 1, 6)
    proof = offline.derive(original, witness)
    transferred = offline.assess(original, witness, json.loads(json.dumps(proof)))
    assert json.loads(proof["lower_proof"][1]["terms"][0][0])[0] == "energy"
    assert transferred["lower_bound"] == transferred["upper"]
    reduced, remaining, _ = fold.fold(original, transferred["restrictions"])
    result = stage2.solve(reduced, remaining, transferred["upper"], fold_singletons=True, check_inst=original)
    assert result["validation"]["ok"] and result["value"] == transferred["lower_bound"]
    print(f"\nMEASURED {rounds} rounds, {info['ops']} cut ops, Stage 2 optimum {result['value']}")


def test_offline_resource_exclusion_prices_mandatory_work():
    from solver.count_bounds import offline, oracle as fixed_oracle

    def alt(engine):
        return {"ops": [{"id": "work", "engine": engine, "words": 1}], "out": "work"}

    original = {
        "horizon": 2,
        "scratch_words": 4,
        "resources": {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1},
        "sites": [
            {"id": "dispatch", "alts": {"simple": alt("alu"), "costly": alt("flow")}},
            {"id": "always", "alts": {"flow": alt("flow")}},
        ],
    }
    result = stage2.solve(original, {"fix": {"dispatch": "simple"}})
    assert result["status"] == "OPTIMAL" and result["value"] == 1
    proof = offline.derive(original, result["schedule"])
    [(site, choice, claim)] = proof["excludes"]
    assert (site, choice) == ("dispatch", "costly")
    assert [json.loads(name)[0] for name, _ in claim["terms"]] == ["energy", "one-of-lower"]
    transferred = offline.assess(original, result["schedule"], proof)
    assert transferred["restrictions"] == {"fix_not": {"dispatch": ["costly"]}}
    oracle = fixed_oracle.exhaustive(original)
    assert oracle["values"] == {
        (("always", "flow"), ("dispatch", "simple")): 1,
        (("always", "flow"), ("dispatch", "costly")): 2,
    }


def test_offline_and_exact_stage_resolve_external_before_local_id():
    from solver.count_bounds import offline, oracle as fixed_oracle

    original = inst("adv_tie_at_U")
    original["inputs"].update({k: {"ready": 0, "words": 1} for k in ("o", "o2")})
    original["resources"]["flow"] = 3
    # These reads now refer to the external value, as in the original Stage 2
    # resolver. The local ops called o still issue, but do not precede the reads.
    exact = fixed_oracle.exhaustive(original)
    result = stage2.solve(original)
    assert result["value"] == exact["optimum"] == 2 and result["validation"]["ok"]
    proof = offline.derive(original, result["schedule"])
    verified = offline.assess(original, result["schedule"], proof)
    assert verified["lower_bound"] == 2
    assert verified["restrictions"] == {}
    assert len(exact["optimal"]) == 4


@pytest.mark.parametrize("change", ["fractional_address", "negative_width", "fractional_background"])
def test_offline_rejects_scratch_domains_that_are_not_integer_rectangles(change):
    from solver.count_bounds import offline

    original = inst("adv_tie_at_U")
    witness = greedy_schedule(original)
    proof = offline.derive(original, witness)
    if change == "fractional_address":
        original["inputs"]["fixed"] = {"addr": 0.5, "words": 1}
    elif change == "negative_width":
        original["sites"][0]["alts"]["a"]["ops"][0]["words"] = -1
    else:
        original["background"] = {"scratch_blocks": [{"start": 0, "end": 0.5, "addr": 0, "words": 1}]}
    with pytest.raises(ValueError, match="integer scratch"):
        offline.verify(original, witness, proof)


def test_physical_count_handoff_keeps_source_and_consumer_optimum():
    import gzip

    from solver import witnessed_region
    from solver.count_bounds import physical_region

    fixture = ROOT / "docs/research/adaptive-retiming/instances/graded895_883_885.json.gz"
    with gzip.open(fixture, "rt") as f:
        region = json.load(f)
    inst, source, start = physical_region.project(region)
    assert start == 883 and validate(inst, source)["ok"]
    scalar = "ssa/13398.scalar."
    lane_ticks = sorted(op["cycle"] for key, op in source["ops"].items() if key.startswith(scalar))
    assert lane_ticks == [0] * 6 + [1] * 2
    full, _ = physical_region.solve(region, use_bounds=False)
    cut, plan = physical_region.solve(region)
    assert full["status"] == cut["status"] == "OPTIMAL"
    assert full["lower"] == cut["lower"] == cut["consumer"] == full["consumer"] == 884
    assert cut["sizes"]["variables"] < full["sizes"]["variables"]
    assert cut["sizes"]["constraints"] < full["sizes"]["constraints"]
    facts = cut["checked"]["restrictions"]
    assert set(facts["fix_not"]) == {f"native/884/{j}" for j in (0, 1, 4, 5)}
    assert all(forms == ["scalar"] for forms in facts["fix_not"].values())
    assert {(r["enc"], len(r["sites"]), r["hi"]) for r in facts["count_rows"]} == {("scalar", 8, 1), ("packed", 8, 7)}
    assert plan["ssa/13398"]["form"] == "packed" and plan["native/883/1"]["form"] == "scalar"
    witnessed_region.validate(region, plan)


def test_physical_calendar_requires_complete_binary_lane_provenance(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "docs/research/adaptive-retiming"))
    from region_machine import load as load_calendar

    kernel = {"instrs": [{"alu": []}, {"alu": []}]}
    calendar = {
        "ssa_ops": [
            {
                "id": 10,
                "engine": "valu",
                "opcode": "^",
                "cycle": 1,
                "dest": "v3_v",
                "srcs": [{"VReg": {"id": i, "width": "vector"}} for i in (1, 2)],
            }
        ],
        "shifted_alu_cycles": {"10": [0] * 6 + [1] * 2},
        "vreg_to_addr": {f"VReg {{ id: {i}, width: Vector }}": i * 8 for i in range(1, 4)},
        "ops": [],
    }
    for lane, tick in enumerate(calendar["shifted_alu_cycles"]["10"]):
        slot = ["^", 24 + lane, 8 + lane, 16 + lane]
        kernel["instrs"][tick]["alu"].append(slot)
        calendar["ops"].append({"id": 10000 + lane, "cycle": tick, "engine": "alu", "opcode": "^", "slot": slot})
    kpath, spath = tmp_path / "kernel.json", tmp_path / "ssa.json"
    kpath.write_text(json.dumps(kernel))
    spath.write_text(json.dumps(calendar))
    assert len(load_calendar(kpath, spath)[3]) == 8
    calendar["ops"][2]["id"] += 1
    spath.write_text(json.dumps(calendar))
    with pytest.raises(ValueError, match="unmatched or ambiguous"):
        load_calendar(kpath, spath)


def test_offline_handoff_on_native_window_matches_endpoints_scope(kernel_2r16, monkeypatch):
    from solver.count_bounds import handoff, offline, stage1

    t0, t1 = windows(kernel_2r16)[0]
    instance, source, _ = from_ssa.cut(kernel_2r16, t0, t1)
    cert = offline.derive(instance, source)
    env = handoff.create(
        instance,
        source,
        kernel_2r16,
        {"scope": "pinned native window"},
        provider_selection=[],
        bindings={},
        certificate=cert,
    )
    endpoint = bounds.derive(instance, schedule=source, time_limit=5, det_time=5)
    assert env["upper_bound"] == endpoint["U"]
    for sid, excluded in env["restrictions"].get("fix_not", {}).items():
        assert set(excluded) <= set(endpoint["restrictions"].get("fix_not", {}).get(sid, []))

    def forbidden(*args, **kwargs):
        raise AssertionError("offline reuse called proof generation or Stage 1 solver")

    monkeypatch.setattr(offline, "derive", forbidden)
    monkeypatch.setattr(stage1, "build", forbidden)
    assert (
        handoff.verify(
            instance, source, kernel_2r16, {"scope": "pinned native window"}, env, provider_selection=[], bindings={}
        )["lower_bound"]
        == env["lower_bound"]
    )


def test_shareable_setup_retimes_across_scratch_budget(tmp_path, monkeypatch):
    from solver.count_bounds import offline, oracle as fixed_oracle, upper

    source = {
        "horizon": 5,
        "scratch_words": 3,
        "resources": {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1},
        "setup": {"shared": {"engine": "valu", "words": 1, "release": 0}},
        "background": {"scratch_blocks": [{"start": 0, "end": 2, "addr": 0, "words": 2}]},
        "sites": [
            {
                "id": "read",
                "alts": {
                    a: {
                        "ops": [{"id": "read", "engine": "alu", "preds": ["shared"], "release": 3, "words": 1}],
                        "out": "read",
                    }
                    for a in ("a", "b")
                },
            }
        ],
    }
    witness = greedy_schedule(source)
    assert witness["ops"]["setup_shared"]["cycle"] == 0
    target = dict(source, scratch_words=2)
    assert greedy_schedule(target) is None
    assert not validate(target, witness)["ok"]
    result = upper.reuse_setup_schedule(source, target, witness)
    assert result["U"] == 4 and result["moved_setups"] == {"setup_shared": [0, 2]}
    assert result["schedule"]["encoding"] == witness["encoding"]
    assert validate(target, result["schedule"], 4)["ok"]
    assert witness["ops"]["setup_shared"]["cycle"] == 0
    proof = offline.derive(target, result["schedule"])
    assert offline.assess(target, result["schedule"], proof)["upper"] == 4
    oracle_result = fixed_oracle.exhaustive(target)
    assert oracle_result["optimum"] == 4 and len(oracle_result["optimal"]) == 2

    unavailable = dict(target, resources=dict(source["resources"], valu=0))
    result = upper.reuse_setup_schedule(source, unavailable, witness)
    assert result == {"U": None, "schedule": None, "moved_setups": {}}
    with pytest.raises(ValueError, match="same scheduling graph"):
        upper.reuse_setup_schedule(source, dict(target, horizon=6), witness)

    def unexpected_solve(*args, **kwargs):
        pytest.fail("constructive witness reuse called an exact upper or endpoint solver")

    monkeypatch.setattr(stage2, "solve", unexpected_solve)
    reused = upper.upper_bound(target, method="exact", setup_source=(source, witness))
    assert reused["U"] == 4 and reused["moved_setups"] == {"setup_shared": [0, 2]}
    checked = bounds.derive(target, setup_source=(source, witness), endpoint=fake_endpoint("UNKNOWN"))
    assert checked["U"] == 4 and checked["U_source"] == "compatible setup placement, validated"
    refused = bounds.derive(unavailable, setup_source=(source, witness), endpoint=unexpected_solve)
    assert refused["U"] is None and refused["restrictions"] == {}

    from solver.count_bounds.__main__ import main

    source_path, target_path, schedule_path, proof_path = (
        tmp_path / f"{x}.json" for x in ("source", "target", "schedule", "proof")
    )
    source_path.write_text(json.dumps(source))
    target_path.write_text(json.dumps(target))
    schedule_path.write_text(json.dumps(witness))
    monkeypatch.setattr(bounds, "derive", unexpected_solve)
    assert (
        main(
            [
                "bounds",
                str(target_path),
                "--offline",
                "--setup-source",
                str(source_path),
                "--setup-schedule",
                str(schedule_path),
                "--out",
                str(proof_path),
            ]
        )
        == 0
    )
    assert json.loads(proof_path.read_text())["upper"] == 4


def test_setup_witness_reuses_a_checked_compiler_window():
    from solver.count_bounds import offline, upper

    source = inst("iso4")
    recorded_optima = oracle("iso4")
    # A recorded optimal form that actually uses the shared broadcast.
    selection = next(vec for vec in recorded_optima["optimal_assignments"] if "a" in vec.values())
    witness = stage2.solve(source, {"fix": selection}, upper=recorded_optima["optimum"])["schedule"]
    original_cycle = witness["ops"]["setup_bcast3"]["cycle"]
    # Derive a fixed capacity reservation for its old issue cycle. Other
    # source work stays pinned. The target has exactly the same graph.
    from solver.count_bounds.validate import required

    need = required(source, selection)
    used = sum(
        op["cycle"] == original_cycle and not op["shifted"] and need[name]["engine"] == "valu"
        for name, op in witness["ops"].items()
    )
    reservation = source["resources"]["valu"] - used + 1
    target = dict(
        source, background=dict(source.get("background", {}), usage={"valu": {str(original_cycle): reservation}})
    )
    assert not validate(target, witness)["ok"]
    result = upper.reuse_setup_schedule(source, target, witness)
    assert result["U"] == recorded_optima["optimum"]
    assert result["moved_setups"]["setup_bcast3"][0] == original_cycle
    assert validate(target, result["schedule"], result["U"])["ok"]
    proof = offline.derive(target, result["schedule"])
    checked = offline.assess(target, result["schedule"], proof)
    assert checked["upper"] == checked["lower_bound"] == 43
    assert checked["restrictions"] == {"fix_not": {"1990": ["a", "c"]}}
    print(
        f"\nMEASURED native-window reservation: VALU {reservation}@{original_cycle}, "
        f"setups {result['moved_setups']}, valid U={result['U']}"
    )
