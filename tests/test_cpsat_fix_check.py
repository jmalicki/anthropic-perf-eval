"""Guard the fixed-target check without importing or running OR-Tools."""

import json
import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "research"))
import cpsat_fix_check as check  # noqa: E402


def model(cycle=1, domain=(0, 10)):
    return SimpleNamespace(
        variables=[SimpleNamespace(name="c0", domain=list(domain)), SimpleNamespace(name="makespan", domain=[0, 10])],
        constraints=[],
        solution_hint=SimpleNamespace(vars=[0, 1], values=[cycle, cycle]),
    )


def schedule(cycle=1):
    return [
        {
            "id": 7,
            "engine": "alu",
            "opcode": "add",
            "dest": 2,
            "srcs": [],
            "dep_ids": [],
            "mem_deps": [],
            "cycle": cycle,
        }
    ]


def validate(source, target, hint_ops, target_ops, assign):
    ops, _ = check.index_ops(source)
    hint = dict(zip(source.solution_hint.vars, source.solution_hint.values))
    check.validate_solve_inputs(source, ops, hint, hint_ops, target_ops, target, assign)


def test_complete_matched_target_is_accepted():
    validate(model(), model(2), schedule(), schedule(2), {0: 2, 1: 2})


@pytest.mark.parametrize("case", ["json", "missing", "graph", "cycle", "duplicate"])
def test_incomplete_or_ambiguous_target_is_rejected(case):
    source, target = model(), model(2)
    hssa, tssa, assign = schedule(), schedule(2), {0: 2, 1: 2}
    if case == "json":
        target = None
    elif case == "missing":
        assign = {}
    elif case == "graph":
        tssa[0]["dep_ids"] = [4]
    elif case == "cycle":
        tssa[0]["cycle"] = 3
    else:
        target.variables.append(SimpleNamespace(name="c0", domain=[0, 10]))
    with pytest.raises(ValueError):
        validate(source, target, hssa, tssa, assign)


def test_absent_empty_memory_edges_and_duplicate_auxiliary_names():
    source, target = model(), model(2)
    target.variables.extend([SimpleNamespace(name="aux", domain=[0, 1]), SimpleNamespace(name="aux", domain=[0, 1])])
    target_ops = schedule(2)
    del target_ops[0]["mem_deps"]
    validate(source, target, schedule(), target_ops, {0: 2, 1: 2})


def test_select_literal_transfer_preserves_polarity():
    source, target = model(), model(2)
    source.variables.append(SimpleNamespace(name="source_choice", domain=[0, 1]))
    target.variables.append(SimpleNamespace(name="target_choice", domain=[0, 1]))
    source.constraints.append(SimpleNamespace(name="makespan_ge_select_fma_0", enforcement_literal=[2]))
    target.constraints.append(SimpleNamespace(name="makespan_ge_select_fma_0", enforcement_literal=[-3]))
    assign = {}
    check.transfer_selects(source, target, {2: 0}, assign)
    assert assign == {2: 1}


@pytest.mark.parametrize("which,name", [("source", "cse_sub_active_0"), ("target", "cse_sub_cycle_0")])
def test_cse_models_fail_closed(which, name):
    source, target = model(), model(2)
    getattr(locals()[which], "variables").append(SimpleNamespace(name=name, domain=[0, 1]))
    with pytest.raises(ValueError, match="CSE shared-SUB timing is unsupported"):
        validate(source, target, schedule(), schedule(2), {0: 2, 1: 2})


def test_widening_does_not_match_unrelated_c_variables():
    assert not check.widenable_time("cse_sub_active_0")
    assert not check.widenable_time("const_choice_0")
    assert check.widenable_time("completion_c0")


@pytest.mark.parametrize("name", ["const_choice_0", "const_choice_enc_0_0"])
def test_const_choice_and_optional_metadata_are_required(name):
    source, target = model(), model(2)
    for m in (source, target):
        m.variables.append(SimpleNamespace(name=name, domain=[0, 1]))
        m.solution_hint.vars.append(2)
        m.solution_hint.values.append(1)
    hssa, tssa = schedule(), schedule(2)
    hssa[0]["const_encodings"] = [{"enc": "load"}]
    tssa[0]["const_encodings"] = [{"enc": "load"}]
    validate(source, target, hssa, tssa, {0: 2, 1: 2, 2: 1})
    with pytest.raises(ValueError, match="incomplete"):
        validate(source, target, hssa, tssa, {0: 2, 1: 2})
    tssa[0]["const_encodings"] = [{"enc": "add_imm"}]
    with pytest.raises(ValueError, match="const_encodings"):
        validate(source, target, hssa, tssa, {0: 2, 1: 2, 2: 1})


def test_out_of_domain_value_never_reaches_solver(tmp_path, monkeypatch, capsys):
    source, target = model(domain=(0, 1)), model(2)
    hint_file = tmp_path / "hint.json"
    target_file = tmp_path / "target.json"
    hint_file.write_text(json.dumps({"ssa_ops": schedule()}))
    target_file.write_text(json.dumps({"ssa_ops": schedule(2)}))
    monkeypatch.setattr(check, "load_model", lambda path: source if path == "source.pb" else target)
    monkeypatch.setattr(check, "solve", lambda *args, **kwargs: pytest.fail("solver must not run"))
    monkeypatch.setattr(
        sys, "argv", ["check", "source.pb", str(hint_file), str(target_file), "--target-model", "target.pb", "--solve"]
    )
    assert check.main() == 1
    assert "outside domains" in capsys.readouterr().err


def test_wrong_expected_makespan_never_reaches_solver(tmp_path, monkeypatch, capsys):
    source, target = model(), model(2)
    hint_file, target_file = tmp_path / "hint.json", tmp_path / "target.json"
    hint_file.write_text(json.dumps({"ssa_ops": schedule()}))
    target_file.write_text(json.dumps({"ssa_ops": schedule(2)}))
    monkeypatch.setattr(check, "load_model", lambda path: source if path == "source.pb" else target)
    monkeypatch.setattr(check, "solve", lambda *args, **kwargs: pytest.fail("solver must not run"))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "check",
            "source.pb",
            str(hint_file),
            str(target_file),
            "--target-model",
            "target.pb",
            "--solve",
            "--expected-makespan",
            "891",
        ],
    )
    assert check.main() == 1
    assert "target makespan 2 does not match expected 891" in capsys.readouterr().err


class FakeProto:
    def __init__(self, value):
        self.value = value

    def SerializeToString(self, deterministic=False):
        return self.value.encode()


def full_model():
    m = model()
    m.variables.extend(
        [
            SimpleNamespace(name="cse_sub_active_0", domain=[0, 1]),
            SimpleNamespace(name="cse_sub_cycle_0", domain=[0, 10]),
            SimpleNamespace(name="", domain=[7, 7]),
        ]
    )
    m.solution_hint.vars.extend([2, 3])
    m.solution_hint.values.extend([1, 4])
    m.constraints = [FakeProto("a"), FakeProto("b")]
    m.objective = FakeProto("obj")
    m.floating_point_objective = FakeProto("")
    m.assumptions = []
    return m


def test_full_hint_fixes_cse_and_fills_singletons():
    source, target = full_model(), full_model()
    assign = check.full_hint_assignment(source, target)
    assert assign == {0: 1, 1: 1, 2: 1, 3: 4, 4: 7}
    ops, _ = check.index_ops(source)
    check.validate_solve_inputs(source, ops, {0: 1}, schedule(), schedule(), target, assign, full_vector=True)


def test_full_hint_rejects_reordered_rows_and_partial_hints():
    source, target = full_model(), full_model()
    target.constraints.reverse()
    with pytest.raises(ValueError, match="constraints or order"):
        check.full_hint_assignment(source, target)
    target.constraints.reverse()
    target.solution_hint.vars.pop()
    target.solution_hint.values.pop()
    with pytest.raises(ValueError, match="missing non-singleton"):
        check.full_hint_assignment(source, target)


def test_full_hint_requires_source_domain_containment():
    source, target = full_model(), full_model()
    source.variables[3].domain = [0, 3]
    with pytest.raises(ValueError, match="outside a model domain"):
        check.full_hint_assignment(source, target)


@pytest.mark.parametrize("argv", [["source.pb", "one.json", "--full-hint"], ["source.pb"]])
def test_json_pair_required_except_full_hint(argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["check", *argv])
    with pytest.raises(SystemExit) as exc:
        check.main()
    assert exc.value.code == 2


def test_full_response_requires_exact_vector():
    check.validate_full_response({0: 1, 1: 2}, [1, 2])
    for response in ([1], [1, 3], [1, 2, 0]):
        with pytest.raises(ValueError, match="does not match"):
            check.validate_full_response({0: 1, 1: 2}, response)


def test_full_hint_without_json_accepts_only_exact_response(monkeypatch, capsys):
    class CopyableModel:
        def CopyFrom(self, other):
            self.__dict__.update(copy.deepcopy(other.__dict__))

    source, target = CopyableModel(), CopyableModel()
    source.__dict__.update(full_model().__dict__)
    target.__dict__.update(full_model().__dict__)
    source.search_strategy = []
    monkeypatch.setattr(check, "load_model", lambda path: source if path == "source.pb" else target)
    monkeypatch.setattr(
        sys,
        "argv",
        ["check", "source.pb", "--full-hint", "--solve", "--target-model", "target.pb", "--expected-makespan", "1"],
    )
    response = SimpleNamespace(solution=[1, 1, 1, 4, 7], deterministic_time=0.0, wall_time=0.0)
    monkeypatch.setattr(check, "solve", lambda *args, **kwargs: ("FEASIBLE", 1, 1, response, None))
    assert check.main() == 0
    assert "native graph identity not checked" in capsys.readouterr().out
    response.solution[3] = 5
    assert check.main() == 1
    assert "does not match" in capsys.readouterr().err
