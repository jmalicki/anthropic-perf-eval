"""emission_structure solve --judge valid (promotion step c): the Stage 1 result becomes a plan
through solver.stage1_plan, with a stage1 block of predicted bounds and restrictions. The
CP-SAT solve runs in a child process (scripts/stage1_judge.py), never in this one."""

import json
from pathlib import Path

from scripts import emission_structure
from scripts.research import stage1_features as sf
from solver.stage1_plan import literals_from_plan

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "docs/studies/stage1-portable-address-902-plan.json"


def toy_table(tmp_path):
    # Only header-read pays (600 -> 540 lanes): the judge must pick HR and nothing else.
    base = {"arith:0:0": 600}
    probes = {"base": base, **{g: base for g in sf.GLOBALS}, "HR": {"arith:0:0": 540}}
    p = tmp_path / "table.json"
    p.write_text(json.dumps(sf.table_from_probes(probes)))
    return p


def test_judge_valid_writes_a_round_tripping_plan(tmp_path, capsys):
    out = tmp_path / "plan.json"
    rc = emission_structure.main(
        [
            "solve",
            "--judge",
            "valid",
            "--stage1-table",
            str(toy_table(tmp_path)),
            "--base-plan",
            str(BASE),
            "--out",
            str(out),
            "--memory-contract",
            "frame-preserving",
        ]
    )
    assert rc == 0
    plan = json.loads(out.read_text())
    assert plan["transform"][-1] == "header-read"
    lits = literals_from_plan(plan, json.loads(BASE.read_text()))
    assert [g for g, on in lits["globals"].items() if on] == ["HR"]
    s1 = plan["stage1"]
    assert s1["judge"] == "valid" and s1["predicted_joint_bound"] == 9
    assert s1["report"]["greedy_judge"] == "not run"
    assert any(r.startswith("H:") for r in s1["restrictions"])
    assert all(r[:2] in ("D:", "H:") for r in s1["restrictions"])
    assert any("tree-access encodings" in r for r in s1["restrictions"])


def test_lp_rank_orders_by_fine_lp_then_joint(monkeypatch):
    from scripts import stage1_judge

    lp = {("a", 12): 890, ("b", 12): 886, ("c", 12): 886, ("a", 24): 891, ("b", 24): 888, ("c", 24): 887}
    monkeypatch.setattr(stage1_judge, "lp_bound", lambda ssa, fine, start: {"lp_bound": lp[(ssa, fine)]})
    cands = [{"index": i, "scheduler_json": n, "measured_joint": {"joint": [880 + i, 0]}} for i, n in enumerate("abc")]
    ranked = stage1_judge.lp_rank(cands, fine_top=2)
    assert [c["scheduler_json"] for c in ranked] == ["c", "b", "a"]  # fine 24 decides among the top 2
    assert "lp24" not in ranked[2]


def test_lp_filter_needs_measure(tmp_path):
    import pytest

    with pytest.raises(SystemExit):
        emission_structure.main(
            [
                "solve",
                "--judge",
                "valid",
                "--stage1-table",
                "t",
                "--base-plan",
                str(BASE),
                "--out",
                "o",
                "--lp-filter",
                "2",
            ]
        )


def test_unregistered_offer_is_refused_before_solving(tmp_path):
    import pytest

    with pytest.raises(SystemExit):
        emission_structure.main(
            [
                "solve",
                "--judge",
                "valid",
                "--stage1-table",
                str(toy_table(tmp_path)),
                "--base-plan",
                str(BASE),
                "--out",
                str(tmp_path / "o.json"),
                "--offer",
                "CHAIN,x.json",
            ]
        )
    assert not (tmp_path / "o.json").exists()
