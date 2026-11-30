"""Acceptance of the vertical slice on tiny instances: every assignment solved exactly by an
independent oracle, then (a) Stage 1 certificates contain every optimum, (b) Stage 2 selection is
optimal and a member of the optimal set, (c) kernel replay when a producer materialises one."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from solver.count_bounds import oracle
from solver.count_bounds.acceptance import AcceptanceFailure, Producer, accept
from solver.count_bounds.instance import INSTANCE_DIR, load
from solver.count_bounds.validate import validate

from .producers import DEEP, SHALLOW, json_producer


@pytest.mark.parametrize("producer", SHALLOW, ids=lambda p: p.name)
def test_acceptance_shallow(producer):
    rep = accept(producer)
    print(f"\nACCEPTANCE {producer.name}: optimum {rep['optimum']}, {rep['n_optimal']}/{rep['n_assignments']} "
          f"assignments optimal, checks {rep['checks']}")
    # a U method that yields no validated schedule restricts nothing (documented fail-open); at least
    # one method must have produced a certificate, or A and B would be vacuous
    assert "O" in rep["checks"] and any(c.startswith("A[") for c in rep["checks"]), rep


@pytest.mark.deep
@pytest.mark.parametrize("producer", DEEP, ids=lambda p: p.name)
def test_acceptance_deep(producer):
    rep = accept(producer)
    print(f"\nACCEPTANCE {producer.name}: optimum {rep['optimum']}, {rep['n_optimal']}/{rep['n_assignments']} "
          f"assignments optimal, checks {rep['checks']}")


# ---------------------------------------------------------------------------------------------
# The oracle against the study's independent oracle, and the harness is not vacuous
# ---------------------------------------------------------------------------------------------
def test_oracle_matches_study_oracle_adv_correlated():
    inst = load(INSTANCE_DIR / "adv_correlated.json")
    orc = json.loads((INSTANCE_DIR / "adv_correlated.oracle_optima.json").read_text())
    r = oracle.exhaustive(inst)
    key = lambda e: tuple(sorted((str(k), v) for k, v in e.items()))  # noqa: E731
    assert r["optimum"] == orc["optimum"]
    assert {key(e) for e in r["optimal"]} == {key(e) for e in orc["optimal_assignments"]}


@pytest.mark.deep
def test_oracle_matches_study_oracle_iso4():
    inst = load(INSTANCE_DIR / "iso4.json")
    orc = json.loads((INSTANCE_DIR / "iso4.oracle_optima.json").read_text())
    r = oracle.exhaustive(inst)
    key = lambda e: tuple(sorted((str(k), v) for k, v in e.items()))  # noqa: E731
    assert r["optimum"] == orc["optimum"]
    assert {key(e) for e in r["optimal"]} == {key(e) for e in orc["optimal_assignments"]}


def test_oracle_schedules_validate_and_a_corrupted_one_does_not():
    inst = load(INSTANCE_DIR / "adv_correlated.json")
    r = oracle.exhaustive(inst)
    sched = next(iter(r["schedules"].values()))
    assert validate(inst, sched)["ok"]
    bad = copy.deepcopy(sched)
    victim = next(n for n in bad["ops"] if ".r." in n)
    bad["ops"][victim]["cycle"] = 0
    assert not validate(inst, bad)["ok"]


def test_a_certificate_that_excludes_an_optimum_is_caught(monkeypatch):
    """Inject a certificate that forbids one optimal alternative: check A must fail."""
    from solver.count_bounds import bounds
    real = bounds.derive

    def lying(inst, *a, **kw):
        cert = real(inst, *a, **kw)
        orc = oracle.exhaustive(inst)
        enc = orc["optimal"][0]
        sid, alt = next(iter(enc.items()))
        cert["restrictions"] = {"fix_not": {sid: [alt]}}
        return cert

    monkeypatch.setattr(bounds, "derive", lying)
    with pytest.raises(AcceptanceFailure, match="A U"):
        accept(json_producer("synth_quota"))


def test_a_nonoptimal_stage2_selection_is_caught(monkeypatch):
    from solver.count_bounds import stage2
    real = stage2.solve

    def worse(*a, **kw):
        r = real(*a, **kw)
        r["value"] = r["value"] + 1
        return r

    monkeypatch.setattr(stage2, "solve", worse)
    with pytest.raises(AcceptanceFailure, match=r"^(O: Stage 2 optimum|B U)"):
        accept(json_producer("synth_quota"))


# ---------------------------------------------------------------------------------------------
# Kernel replay (check C): runs where a kernel and its scheduler JSON exist
# ---------------------------------------------------------------------------------------------
KERNEL = os.environ.get("ACCEPTANCE_KERNEL")
SSA = os.environ.get("ACCEPTANCE_SSA")


@pytest.mark.skipif(not (KERNEL and SSA), reason="set ACCEPTANCE_KERNEL and ACCEPTANCE_SSA (kernel JSON, scheduler JSON)")
def test_replay_accepts_a_good_kernel_and_rejects_a_corrupted_one(tmp_path):
    from solver.count_bounds import replay
    out = replay.replay(KERNEL, SSA)
    assert "PROVED" in out["dataflow"] and out["cycles"] > 0
    k = json.loads(Path(KERNEL).read_text())
    # swap two XOR operands' destinations in the middle of the kernel: output must change
    bad = copy.deepcopy(k)
    for b in bad["instrs"][len(bad["instrs"]) // 2:]:
        if b.get("valu"):
            op = next((o for o in b["valu"] if o[0] == "^"), None)
            if op:
                op[1] = op[2]
                break
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(replay.ReplayFailure):
        replay.replay(path, SSA)


# Instance directories from other lanes, e.g. ACCEPTANCE_LANE_A_DIR=<acceptance_cut --out-dir>.
# Each instance is a scoped window: a pass is a statement about that window only.
from .producers import env_producers  # noqa: E402


@pytest.mark.parametrize("producer", env_producers("ACCEPTANCE_LANE_A_DIR"), ids=lambda p: p.name)
def test_acceptance_lane_a(producer):
    rep = accept(producer)
    print(f"\nACCEPTANCE lane A {producer.name}: optimum {rep['optimum']}, {rep['n_optimal']}/{rep['n_assignments']}")
