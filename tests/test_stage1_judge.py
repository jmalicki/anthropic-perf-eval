"""emission_structure solve --judge valid (promotion step c): the Stage 1 result becomes a plan
through solver.stage1_plan, with a stage1 block of predicted bounds and restrictions. The
CP-SAT solve runs in a child process (scripts/stage1_judge.py), never in this one."""

import hashlib
import json
from pathlib import Path

import pytest

from scripts import emission_structure
from scripts.research import stage1_features as sf
from solver.count_bounds.record_layouts import verify_shape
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
    base = json.loads(BASE.read_text()) | {"memory_contract": "graded"}
    base_path = tmp_path / "base.json"
    base_path.write_text(json.dumps(base))
    out = tmp_path / "plan.json"
    rc = emission_structure.main(
        [
            "solve",
            "--judge",
            "valid",
            "--stage1-table",
            str(toy_table(tmp_path)),
            "--base-plan",
            str(base_path),
            "--out",
            str(out),
            "--memory-contract",
            "frame-preserving",
        ]
    )
    assert rc == 0
    plan = json.loads(out.read_text())
    assert plan["transform"][-1] == "header-read"
    lits = literals_from_plan(plan, base)
    assert [g for g, on in lits["globals"].items() if on] == ["HR"]
    s1 = plan["stage1"]
    assert s1["judge"] == "valid" and s1["predicted_joint_bound"] == 9
    assert plan["memory_contract"] == plan["build_options"]["memory_contract"] == "frame-preserving"
    assert s1["memory_contract"] == "frame-preserving"
    assert s1["solver_cost"]["complete"] and s1["solver_cost"]["deterministic_budget"] == 10.0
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


def test_measured_plan_keeps_top_level_native_options(tmp_path, monkeypatch):
    from scripts import stage1_judge
    from scripts.research import greedy_neighbourhood

    plan = {
        "rounds": 8,
        "transform": ["packet-grandchild-bank"],
        "packet_grandchild_bank_sites": [],
        "packet_grandchild_bank_limit": None,
        "packet_records": [{"depth": 5, "offset": 256, "fields": [0, 1, 2], "lease_values": True, "users": [3]}],
        "packet_family_exclude": [3],
        "memory_contract": "graded",
        "build_options": {"packet_grandchild_bank_limit": 32, "greedy_priority": "wavefront"},
    }

    def build(source, options, rounds, workdir, tag, encoding):
        assert source is plan and rounds == 8
        assert options == {k: v for k, v in plan.items() if k not in {"rounds", "build_options"}} | {
            "use_greedy": True,
            "greedy_priority": "wavefront",
        }
        return {"cycles": 123, "proved": True, "passed": True}

    monkeypatch.setattr(greedy_neighbourhood, "build_one", build)
    assert stage1_judge.build_candidate(plan, tmp_path, "judge", None)["proved_and_passed"]


@pytest.mark.parametrize("override", [None, "ab"])
def test_judge_reports_address_override_and_solves_the_calibration_snapshot(tmp_path, monkeypatch, override):
    from scripts import stage1_judge

    table = toy_table(tmp_path)
    calibration = table.read_bytes()
    base = json.loads(BASE.read_text())
    forms = {"r8.g3": "b"}
    base["address_forms"] = base["build_options"]["address_forms"] = forms
    base_path, out = tmp_path / "base.json", tmp_path / "chosen.json"
    base_path.write_text(json.dumps(base))

    solve = stage1_judge.stage1_results

    def solve_snapshot(snapshot, *args):
        assert Path(snapshot).read_bytes() == calibration
        table.write_text("{}")
        return solve(snapshot, *args)

    def measure(plan, workdir, tag, encoding):
        assert plan["address_forms"] == forms
        assert encoding == override
        return {"cycles": 123, "proved_and_passed": True, "error": None}

    monkeypatch.setattr(stage1_judge, "stage1_results", solve_snapshot)
    monkeypatch.setattr(stage1_judge, "build_candidate", measure)
    argv = [
        "solve",
        "--judge",
        "valid",
        "--stage1-table",
        str(table),
        "--base-plan",
        str(base_path),
        "--out",
        str(out),
        "--measure",
    ]
    if override is not None:
        argv.extend(("--address-encoding", override))
    assert emission_structure.main(argv) == 0
    plan = json.loads(out.read_text())
    assert plan["address_forms"] == forms
    assert plan["stage1"]["table_sha256"] == hashlib.sha256(calibration).hexdigest()
    assert plan["stage1"]["report"].get("address_encoding_override") == override


def test_lp_filter_needs_measure(tmp_path):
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


def structural_table(record_depth=None):
    # Two opposing resource rows cross at exactly 16 changed groups. Increasing
    # either row with an unrelated global/site cannot improve the objective.
    arith, flow = "arith:0:0", "flow:0:0"
    unrelated = {arith: 60, flow: 1}
    coef = {key: unrelated for key in [*sf.GLOBALS, "site:4", "site:15"]}
    if record_depth is not None:
        base = {arith: 3840, flow: 0}
        coef.update({"bank_off": {flow: 1}, f"record:d{record_depth}": {arith: -60, flow: 1}})
    else:
        base = {arith: 3840, flow: 32}
        coef["bank_off"] = {arith: -60, flow: 1}
    return {"base": base, "coef": coef, "interactions": {}}


def solve_plan(tmp_path, base, table):
    base_path, table_path, out = (tmp_path / name for name in ("base.json", "table.json", "chosen.json"))
    base_path.write_text(json.dumps(base))
    table_path.write_text(json.dumps(table))
    argv = [
        "solve",
        "--judge",
        "valid",
        "--stage1-table",
        str(table_path),
        "--base-plan",
        str(base_path),
        "--out",
        str(out),
    ]
    assert emission_structure.main(argv) == 0
    return json.loads(out.read_text())


def native_graph(tmp_path, plan):
    from kernel_build_args import args_to_build_kwargs
    from scheduler_rs import build_tick_tock_kernel_ssa

    # Exercise the native plan's top-level settings, as for --emission-plan.
    extra = {
        "packet_grandchild_bank_sites",
        "packet_grandchild_bank_limit",
        "packet_records",
        "packet_family_exclude",
        "memory_contract",
    }
    options = {key: value for key, value in plan["build_options"].items() if key not in extra}
    path = tmp_path / "native.ssa.json"
    kwargs = args_to_build_kwargs(**options, emission_plan=plan, use_git_sha=False, output_json=str(path))
    build_tick_tock_kernel_ssa(**(kwargs | {"emit_only": True, "verbose": False}))
    return kwargs, json.loads(path.read_text())


def test_judge_materializes_solver_bank_mask_in_native_ssa(tmp_path):
    base = json.loads(BASE.read_text())
    plan = solve_plan(tmp_path, base, structural_table())
    choices = literals_from_plan(plan, base)
    off = set(choices["banks_off"])
    assert len(off) == 16
    assert plan["stage1"]["predicted_joint_bound"] == 48
    kwargs, graph = native_graph(tmp_path, plan)
    enabled = sorted(set(range(32)) - off)
    assert kwargs["packet_grandchild_bank_sites"] == [(7, group) for group in enabled]
    stores = [op for op in graph["ssa_ops"] if op["opcode"] == "store" and (op.get("region") or {}).get("round") == 7]
    assert sorted({op["region"]["group"] for op in stores}) == enabled
    assert len(stores) == 32 * len(enabled)


@pytest.mark.parametrize("depth", [3, 5])
def test_judge_materializes_calibrated_record_users_in_native_ssa(tmp_path, depth):
    base = json.loads(BASE.read_text())
    # The calibration fixture has no family at D3 and leaves the explicitly
    # leased Values window to the record after all R7 banks are disabled.
    layout = {
        "shallow_packet_groups": [],
        "deep_pointer_mode": "off",
        "deep_pointer_prefix": None,
        "packet_address_reuse_prefix": None,
        "packet_address_flow_bias": False,
    }
    base.update(layout)
    base["build_options"].update(layout)
    descriptor = {"depth": depth, "offset": 256, "fields": [0, 1, 2], "lease_values": True}
    visits = {"replace_family_rounds": [5, 6, 7]} if depth == 5 else {}
    table = structural_table(depth) | {"record_templates": {f"record:d{depth}": descriptor | visits}}
    plan = solve_plan(tmp_path, base, table)
    choices = literals_from_plan(plan, base)
    users = [g for d, g in choices["records"] if d == depth]
    assert len(users) == 16
    assert choices["banks_off"] == list(range(32))
    assert plan["stage1"]["predicted_joint_bound"] == 48
    kwargs, graph = native_graph(tmp_path, plan)
    assert kwargs["packet_grandchild_bank_sites"] == []
    native_records = json.loads(kwargs["packet_records"])
    assert native_records == [descriptor | {"users": users}]
    verify_shape(graph, native_records)
    if depth == 5:
        assert kwargs["packet_family_exclude"] == users
        assert choices["replaced_family_sites"] == [[rnd, group] for rnd in (5, 6, 7) for group in users]
        # User groups now gather the D7 node. The remaining groups retain the
        # three-level packet and still execute the original scratch selection.
        ops = graph["ssa_ops"]
        r7_gathers = {
            op["region"]["group"]
            for op in ops
            if op["opcode"] in {"load", "vload"} and (op.get("region") or {}).get("round") == 7
        }
        r7_selects = {
            op["region"]["group"]
            for op in ops
            if op["opcode"] == "select_choice" and (op.get("region") or {}).get("round") == 7
        }
        assert r7_gathers == set(users)
        assert r7_selects == set(range(32)) - set(users)
    else:
        d3_lookups = {
            op["region"]["group"]
            for op in graph["ssa_ops"]
            if op["opcode"] == "vload" and (op.get("region") or {}).get("round") == 3
        }
        assert d3_lookups == set(users)


def test_judge_refuses_a_selected_record_without_physical_calibration(tmp_path, capsys):
    base = json.loads(BASE.read_text())
    with pytest.raises(SystemExit):
        solve_plan(tmp_path, base, structural_table(record_depth=3))
    assert "selected record:d3 needs a calibrated native descriptor" in capsys.readouterr().err
    assert not (tmp_path / "chosen.json").exists()
