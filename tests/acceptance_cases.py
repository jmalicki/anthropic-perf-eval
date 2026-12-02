"""Cases run in a child process by tests/test_acceptance_harness.py (the pip OR-Tools package cannot
share a process with scheduler_rs; this file is not collected by the main suite).

Acceptance of the vertical slice on tiny instances: every assignment solved exactly by an
independent oracle, then (a) Stage 1 certificates contain every optimum, (b) Stage 2 selection is
optimal and a member of the optimal set, (c) kernel replay when a producer materialises one."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from scripts.lanewise.pinned_choice import pack_select_choice
from solver.count_bounds import oracle, stage2
from solver.count_bounds.acceptance import AcceptanceFailure, Producer, accept
from solver.count_bounds.instance import INSTANCE_DIR, check_format, load
from solver.count_bounds.validate import validate

from tests.acceptance.producers import DEEP, SHALLOW, json_producer


@pytest.mark.parametrize("producer", SHALLOW, ids=lambda p: p.name)
def test_acceptance_shallow(producer):
    rep = accept(producer)
    print(
        f"\nACCEPTANCE {producer.name}: optimum {rep['optimum']}, {rep['n_optimal']}/{rep['n_assignments']} "
        f"assignments optimal, checks {rep['checks']}"
    )
    # a U method that yields no validated schedule restricts nothing (documented fail-open); at least
    # one method must have produced a certificate, or A and B would be vacuous
    assert "O" in rep["checks"] and any(c.startswith("A[") for c in rep["checks"]), rep


@pytest.mark.deep
@pytest.mark.timeout(1800)  # iso4's oracle is 81 time-indexed solves; slow under machine load
@pytest.mark.parametrize("producer", DEEP, ids=lambda p: p.name)
def test_acceptance_deep(producer):
    rep = accept(producer)
    print(
        f"\nACCEPTANCE {producer.name}: optimum {rep['optimum']}, {rep['n_optimal']}/{rep['n_assignments']} "
        f"assignments optimal, checks {rep['checks']}"
    )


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
@pytest.mark.timeout(1800)  # all 81 assignments must finish before comparing the optimal sets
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


@pytest.mark.skipif(
    not (KERNEL and SSA), reason="set ACCEPTANCE_KERNEL and ACCEPTANCE_SSA (kernel JSON, scheduler JSON)"
)
def test_replay_accepts_a_good_kernel_and_rejects_a_corrupted_one(tmp_path):
    from solver.count_bounds import replay

    out = replay.replay(KERNEL, SSA)
    assert "PROVED" in out["dataflow"] and out["cycles"] > 0
    k = json.loads(Path(KERNEL).read_text())
    # swap two XOR operands' destinations in the middle of the kernel: output must change
    bad = copy.deepcopy(k)
    for b in bad["instrs"][len(bad["instrs"]) // 2 :]:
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
from tests.acceptance.producers import env_producers  # noqa: E402


@pytest.mark.parametrize(
    "producer", env_producers("ACCEPTANCE_LANE_A_DIR") + env_producers("ACCEPTANCE_LANE_B_DIR"), ids=lambda p: p.name
)
def test_acceptance_other_lanes(producer):
    budget = float(os.environ.get("ACCEPTANCE_DET_TIME", "60"))
    try:
        rep = accept(producer, time_limit=max(60.0, 5 * budget), det_time=budget)
    except oracle.Unproved as exc:
        # UNKNOWN proves nothing: report it, do not fail the suite and do not claim a pass
        print(f"\nACCEPTANCE {producer.name}: UNKNOWN ({exc}); nothing concluded")
        pytest.skip(f"oracle did not close within its budget (UNKNOWN, proves nothing): {exc}")
    print(
        f"\nACCEPTANCE {producer.name}: optimum {rep['optimum']}, {rep['n_optimal']}/{rep['n_assignments']}, "
        f"checks {rep['checks']}"
    )


# ---------------------------------------------------------------------------------------------
# Check C pieces: implements (H1) and the memory comparison (H2), without a build
# ---------------------------------------------------------------------------------------------
def _fake_sched(sel_lowering, const_lowering):
    """A minimal scheduler JSON: one select_choice (id 5) and one const_choice (id 6)."""
    ssa = [
        dict(id=5, opcode="select_choice", engine="flow", select_fma_vector_ops=1),
        dict(id=6, opcode="const_choice", engine="load"),
    ]
    ops = [dict(opcode=o, from_select_choice=5) for o in sel_lowering]
    ops += [dict(opcode=o, from_const_choice=6) for o in const_lowering]
    return dict(ssa_ops=ssa, ops=ops)


def test_implements_accepts_the_selection_and_rejects_the_default():
    from solver.count_bounds import replay

    sched = _fake_sched(["vselect"], ["const"])
    out = replay.implements(sched, {"5": "vselect", "6": "load"})
    assert sorted(out["checked"]) == ["5", "6"]
    # the default kernel against a NON-default selection must fail
    with pytest.raises(replay.ReplayFailure, match="selected 'fma', kernel lowered 'vselect'"):
        replay.implements(sched, {"5": "fma", "6": "load"})
    with pytest.raises(replay.ReplayFailure, match="selected 'add_imm'"):
        replay.implements(sched, {"5": "vselect", "6": "add_imm"})
    # the fma path lowers to one multiply_add (select_fma_vector_ops = 1)
    assert replay.implements(_fake_sched(["multiply_add"], ["add_imm"]), {"5": "fma", "6": "add_imm"})


def test_implements_is_not_vacuous():
    from solver.count_bounds import replay

    with pytest.raises(replay.ReplayFailure, match="vacuous"):
        replay.implements(_fake_sched(["vselect"], ["const"]), {"not_an_ssa_id": "a"})
    with pytest.raises(replay.ReplayFailure, match="not checkable"):
        replay.implements(_fake_sched(["vselect"], ["const"]), {"5": "vselect", "x": "a"}, require_all=True)


def test_memory_comparison_checks_indices_unless_values_only():
    from solver.count_bounds import replay

    expected = [0] * 10 + [1, 2, 3, 4]  # indices at 4..7, values from 10
    mem = list(expected)
    assert replay.memory_matches(mem, expected, 4, 10, values_only=False)
    mem[5] = 99  # wrong index
    assert not replay.memory_matches(mem, expected, 4, 10, values_only=False)
    assert replay.memory_matches(mem, expected, 4, 10, values_only=True)  # not compared when values_only
    mem2 = list(expected)
    mem2[11] = 7  # wrong value: fails either way
    assert not replay.memory_matches(mem2, expected, 4, 10, values_only=True)
    assert not replay.memory_matches(mem2, expected, 4, 10, values_only=False)


@pytest.mark.skipif(not (KERNEL and SSA), reason="set ACCEPTANCE_KERNEL and ACCEPTANCE_SSA")
def test_replay_compares_indices_when_the_kernel_does_not_say_values_only(tmp_path):
    """A values-only kernel stores no indices: relabelled as not values_only, replay must fail."""
    from solver.count_bounds import replay

    k = json.loads(Path(KERNEL).read_text())
    assert k["values_only"] is True
    k["values_only"] = False
    path = tmp_path / "k.json"
    path.write_text(json.dumps(k))
    with pytest.raises(replay.ReplayFailure, match="values and indices"):
        replay.replay(path, SSA, dataflow=False)


# ---------------------------------------------------------------------------------------------
# Check C on a kernel the test builds itself (runs in CI: no env vars)
# ---------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def built_2r16(tmp_path_factory):
    """(kernel path, scheduler path) of the 2-round, batch-16 greedy kernel. A subprocess:
    scheduler_rs and the OR-Tools Python package cannot share one process."""
    import subprocess
    import sys
    import importlib.util

    if importlib.util.find_spec("scheduler_rs") is None:  # never import it here: it segfaults next to ortools
        pytest.skip("scheduler_rs is not installed")
    root = Path(__file__).resolve().parent.parent
    d = tmp_path_factory.mktemp("acc_kernel")
    sched, kernel = d / "sched.json", d / "k.json"
    subprocess.run(
        [
            sys.executable,
            str(root / "generate_ssa_kernel.py"),
            "--rounds",
            "2",
            "--batch-size",
            "16",
            "--use-greedy",
            "-q",
            "--output-json",
            str(sched),
            "--save-kernel",
            str(kernel),
        ],
        cwd=root,
        check=True,
        capture_output=True,
        timeout=300,
    )
    return kernel, sched


def _source_encoding_of(sched_path):
    from solver.count_bounds.from_ssa import _source_encoding

    d = json.loads(sched_path.read_text())
    return {
        str(o["id"]): _source_encoding(o, d["ops"])[0]
        for o in d["ssa_ops"]
        if o["opcode"] in ("select_choice", "const_choice")
    }


def test_built_kernel_implements_its_own_encoding_and_not_a_flipped_one(built_2r16):
    from solver.count_bounds import replay

    _, sched = built_2r16
    enc = _source_encoding_of(sched)
    assert enc, "the 2r16 kernel has no choice ops"
    out = replay.implements(sched, enc)
    assert len(out["checked"]) == len(enc)
    flip = {"vselect": "fma", "fma": "vselect", "load": "add_imm", "add_imm": "load"}
    sid = sorted(enc)[0]
    wrong = dict(enc, **{sid: flip[enc[sid]]})
    with pytest.raises(replay.ReplayFailure, match="does not implement"):
        replay.implements(sched, wrong)


def test_built_kernel_replays_at_its_own_size(built_2r16):
    """Tiny size (height 10 is the default but rounds=2, batch=16): the size comes from the kernel."""
    from solver.count_bounds import replay

    kernel, sched = built_2r16
    k = json.loads(kernel.read_text())
    assert (k["rounds"], k["batch_size"]) == (2, 16)
    out = replay.replay(kernel, sched)
    assert "PROVED" in out["dataflow"] and out["cycles"] > 0


def test_implements_requires_the_same_emission_as_the_source():
    from solver.count_bounds import replay

    src = dict(_fake_sched(["vselect"], ["const"]), git_sha="abc", run_options={"rounds": 2, "cpsat_time_limit": 5})
    same = dict(_fake_sched(["vselect"], ["const"]), git_sha="abc", run_options={"rounds": 2, "cpsat_time_limit": 99})
    assert replay.implements(same, {"5": "vselect"}, source=src)  # solver options may differ
    other_sha = dict(same, git_sha="def")
    with pytest.raises(replay.ReplayFailure, match="git_sha"):
        replay.implements(other_sha, {"5": "vselect"}, source=src)
    other_opts = dict(same, run_options={"rounds": 3})
    with pytest.raises(replay.ReplayFailure, match=r"run_options\[rounds\]"):
        replay.implements(other_opts, {"5": "vselect"}, source=src)
    shifted = dict(
        same,
        ssa_ops=[dict(id=5, opcode="select_choice", engine="flow", select_fma_vector_ops=1, dep_ids=[1])]
        + same["ssa_ops"][1:],
    )
    with pytest.raises(replay.ReplayFailure, match="differs from the instance's source"):
        replay.implements(shifted, {"5": "vselect"}, source=src)


def test_built_kernel_implements_with_itself_as_source(built_2r16):
    from solver.count_bounds import replay

    _, sched = built_2r16
    enc = _source_encoding_of(sched)
    assert replay.implements(sched, enc, source=sched)["checked"]


def test_materialising_producer_without_source_is_refused():
    """cb-review: a producer that materialises but gives no source would skip the emission check (H7)."""
    from solver.count_bounds.acceptance import Producer

    prod = json_producer("synth_open")
    mat = Producer(prod.name, prod.instance, materialise=lambda *a: ("k", "s"), uppers=("exact",))
    with pytest.raises(AcceptanceFailure, match="must give `source`"):
        accept(mat)


# ---------------------------------------------------------------------------------------------
# The slice's acceptance case, end to end through accept() (deep: real CP-SAT builds)
# ---------------------------------------------------------------------------------------------
@pytest.mark.deep
@pytest.mark.timeout(3600)
def test_slice_2r16_accept_end_to_end(tmp_path):
    import importlib.util

    if importlib.util.find_spec("scheduler_rs") is None:
        pytest.skip("scheduler_rs is not installed")
    from tests.acceptance.slice_2r16 import producer

    prod = producer(tmp_path)
    rep = accept(prod, time_limit=300, det_time=300)
    print(
        f"\nACCEPTANCE slice_2r16: oracle optimum {rep['optimum']} ({rep['n_optimal']}/{rep['n_assignments']} "
        f"optimal assignments), checks {rep['checks']}"
    )
    print("replay:", json.dumps(rep.get("replay"), default=str)[:1500])
    assert "C" in rep["checks"]


@pytest.mark.deep
@pytest.mark.timeout(3600)
def test_slice_2r16_oracle_vs_forced_rust_enumeration(tmp_path):
    """Per SelectChoice assignment: the independent oracle's optimum on the Python instance against the
    scheduler's own CP-SAT forced to that assignment and solved to a proved optimum. REPORTED, not
    asserted equal: the two models differ in features (see the printed note); only a disagreement in
    which assignments are optimal is flagged for investigation."""
    import importlib.util
    import itertools

    if importlib.util.find_spec("scheduler_rs") is None:
        pytest.skip("scheduler_rs is not installed")
    from tests.acceptance.slice_2r16 import gen, SOLVE, producer

    prod = producer(tmp_path)
    inst = prod.instance()
    orc = oracle.exhaustive(inst, time_limit=300, det_time=300)
    select = sorted(s for s in (str(o["id"]) for o in prod.source["ssa_ops"] if o["opcode"] == "select_choice"))
    rows = []
    for combo in itertools.product(("vselect", "fma"), repeat=len(select)):
        forced = dict(zip(select, combo))
        restr = tmp_path / ("f_" + "_".join(combo) + ".json")
        restr.write_text(
            json.dumps({"fix_not": {s: [e for e in ("vselect", "fma") if e != a] for s, a in forced.items()}})
        )
        _, sched, _ = gen(tmp_path, "f_" + "_".join(combo), [*SOLVE, "--choice-restrictions", str(restr)])
        d = json.loads(sched.read_text())
        proved = d["lb_cycles"] == d["total_cycles"]
        ov = next(v for k, v in orc["values"].items() if all(dict(k)[s] == a for s, a in forced.items()))
        rows.append((combo, ov, d["total_cycles"], proved))
    print(f"\nORACLE vs RUST FORCED (sites {select}): (assignment, oracle optimum, rust cycles, rust proved)")
    for r in rows:
        print("  ", r)
    print(
        "  model differences: the oracle models slots, latency-1 dependences, lane-wise scalar shifts as "
        "8 ALU slots at the op's cycle, exact scratch rectangles; the Rust model has per-lane shift timing, "
        "scratch pool accounting, split shifts and memory edges; the instance cut refuses some of these."
    )
    best_o = min(r[1] for r in rows)
    best_r = min(r[2] for r in rows)
    set_o = {r[0] for r in rows if r[1] == best_o}
    set_r = {r[0] for r in rows if r[2] == best_r}
    print(f"  optimal sets: oracle {sorted(set_o)} vs rust {sorted(set_r)}; agree: {set_o == set_r}")


def _pinned_memory_instance():
    bank = [f"bank{i}" for i in range(8)]
    true_words = [f"t{i}" for i in range(8)]
    false_words = [f"f{i}" for i in range(8)]
    sites = [
        pack_select_choice(
            i,
            state="state",
            pred="pred",
            true_words=true_words,
            false_words=false_words,
            base="base",
            bank_lanes=bank,
            sink_lanes="sink",
            window="w",
        )
        for i in (1, 2)
    ]
    # Keep two lanes per arm in this scheduling fixture. This retains ordering and
    # resource competition without symmetric permutations of 16 independent stores.
    for site in sites:
        for alt in site["alts"].values():
            removed = {op["id"] for op in alt["ops"] if op["id"][-1] in "234567" and op["id"][0] in "xDO"}
            alt["ops"] = [op for op in alt["ops"] if op["id"] not in removed]
            for op in alt["ops"]:
                op["preds"] = [name for name in op["preds"] if name not in removed]
            if "lease" in alt:
                alt["lease"]["from"] = ["D0", "D1"]
    return dict(
        name="pinned_pack_select",
        scope="PINNED owner and engine usage; addresses live at cut",
        horizon=7,
        scratch_words=96,
        resources=dict(alu=1, flow=1, valu=1, load=1, store=1),
        inputs={
            n: dict(ready=0, words=8 if n in ("state", "pred", "sink") else 1)
            for n in [*bank, *true_words, *false_words, "state", "pred", "sink", "base"]
        },
        pinned_windows={"w": dict(read_before=1, cover_after=6, layout_proof="L")},
        sites=sites,
    )


def test_pinned_memory_choices_match_oracle_after_stage1_reduction():
    report = accept(Producer("pinned_pack_select", _pinned_memory_instance, uppers=("exact",)), time_limit=15)
    assert report["checks"] == ["O", "A[exact]", "B[exact]"]
    assert report["n_assignments"] == 4
    assert report["n_optimal"] == 2
    assert report["optimum"] == 7
    (row,) = report["U[exact]"]["restrictions"]["count_rows"]
    assert (row["enc"], row["lo"]) == ("a", 1)


def test_owner_window_exclusion_and_touching_reload():
    inst = _pinned_memory_instance()
    enc = {"1": "mF", "2": "mF"}
    assert stage2.solve(inst, branch={"fix": enc})["status"] == "INFEASIBLE"
    assert oracle.solve_assignment(inst, enc)[0] == "INFEASIBLE"

    inst["horizon"] = 11
    inst["pinned_windows"]["w"]["cover_after"] = 10
    result = stage2.solve(inst, branch={"fix": enc}, first_solution=True, time_limit=15)
    assert result["status"] in ("FEASIBLE", "OPTIMAL")
    assert result["validation"]["ok"]
    sched = result["schedule"]
    starts = {site: min(sched["ops"][f"{site}.mF.D{i}"]["cycle"] for i in range(2)) for site in enc}
    first, second = sorted(starts, key=starts.get)
    assert sched["ops"][f"{first}.mF.R"]["cycle"] == starts[second]

    overlap = copy.deepcopy(sched)
    overlap["ops"][f"{first}.mF.R"]["cycle"] += 1
    assert any("overlap" in e for e in validate(inst, overlap)["errors"])
    before_owner = copy.deepcopy(sched)
    before_owner["ops"][f"{first}.mF.D0"]["cycle"] = 0
    assert any("outside owner cycles" in e for e in validate(inst, before_owner)["errors"])
    during_cover = copy.deepcopy(sched)
    during_cover["ops"][f"{second}.mF.R"]["cycle"] = inst["pinned_windows"]["w"]["cover_after"]
    assert any("outside owner cycles" in e for e in validate(inst, during_cover)["errors"])


def test_pinned_scope_and_complete_window_epoch_required():
    inst = _pinned_memory_instance()
    del inst["scope"]
    with pytest.raises(ValueError, match="PINNED scope"):
        check_format(inst)
    inst["scope"] = "PINNED owner"
    inst["sites"][0]["alts"]["mF"]["ops"][-2]["preds"].remove("O0")
    with pytest.raises(ValueError, match="precede the reload"):
        check_format(inst)


@pytest.mark.parametrize("namespace", ["inputs", "setup", "cross_site"])
def test_pinned_memory_rejects_shadowed_store_dependencies(namespace):
    inst = _pinned_memory_instance()
    if namespace == "cross_site":
        alt = inst["sites"][0]["alts"]["mF"]
        alt["lease"]["from"][0] = "site:2"
        for op in alt["ops"]:
            if op["id"] == "D0":
                op["id"] = "site:2"
            op["preds"] = ["site:2" if pred == "D0" else pred for pred in op["preds"]]
    else:
        inst.setdefault(namespace, {})["D0"] = (
            {"ready": 0, "words": 1} if namespace == "inputs" else {"engine": "alu", "words": 1}
        )
    with pytest.raises(ValueError, match="store IDs must not shadow"):
        check_format(inst)
