import json

import pytest

from scripts import reduced_ladder as ladder
from scripts.reduced_ladder import Bound, Context, Outcome, Program, RUNGS, verdict


def _program(cycles, kind="executed"):
    return Program(cycles, {e: 0 for e in ladder.ENGINES}, "test", cycles_kind=kind)


def test_registry_rungs_are_complete():
    assert RUNGS, "the ladder must register rungs"
    for name, rung in RUNGS.items():
        assert rung.name == name
        assert rung.interface and rung.machine and rung.contract
        assert rung.cost in {"light", "medium", "heavy"}
        assert rung.reference_kind in {"public-tape", "public-motif", "semantic-spec", "serial-control", "none"}
        if rung.run is None:
            assert rung.needs, f"placeholder {name} must say what would fill it"


def test_register_refuses_duplicates():
    rung = next(iter(RUNGS.values()))
    with pytest.raises(ValueError):
        ladder.register(rung)


@pytest.mark.parametrize("native, reference, expected", [
    (4, 5, "BEAT by 1"), (5, 5, "MATCH"), (9, 6, "LOSE by 3"),
    (None, 5, "NO-NATIVE"), (5, None, "NO-REFERENCE"),
])
def test_verdict_compares_executed_cycles(native, reference, expected):
    outcome = Outcome(native=_program(native) if native is not None else None,
                      reference=_program(reference) if reference is not None else None)
    assert verdict(outcome, next(iter(RUNGS.values()))) == expected


def test_uncompacted_reference_span_is_never_compared():
    outcome = Outcome(native=_program(3), reference=_program(9, "uncompacted-span"))
    assert verdict(outcome, next(iter(RUNGS.values()))) == "NO-REFERENCE"


def test_missing_public_tape_is_reported_not_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(ladder, "PUBLIC", tmp_path)
    result = ladder.run_child("warm-packet/full", Context(out=tmp_path, cases=1))
    assert result["status"] == "missing-input"
    assert "public_kernel_archive fetch 880" in result["error"]


def test_semantic_rung_runs_and_checks(tmp_path):
    result = ladder.run_child("bank-handoff/full", Context(out=tmp_path, cases=4))
    assert result["status"] == "ok", result["error"]
    assert result["verdict"] == "NO-REFERENCE"
    native = result["outcome"]["native"]
    assert native["cycles"] >= result["outcome"]["bounds"][0]["cycles"]
    assert sum(native["issues"].values()) > 0


def test_markdown_and_doc_from_saved_results(tmp_path):
    results = {"meta": {"revision": "abc", "cases": 4}, "rungs": {
        "bank-handoff/full": {"status": "ok", "verdict": "NO-REFERENCE", "error": "", "outcome": json.loads(
            json.dumps(ladder.asdict(Outcome(native=_program(5), bounds=[Bound(5, "native lowering family", "x")]))))},
    }}
    table = ladder.markdown_table(results)
    assert "| `bank-handoff/full` | W1 | full | 5 | — | NO-REFERENCE | 0 | ≥5 (native lowering family)" in table
    assert "placeholder" in table and "not run" in table
    doc = tmp_path / "ladder.md"
    ladder.write_doc(doc, results)
    text = doc.read_text()
    assert text.startswith("# Reduced reference ladder") and "## Rungs" in text


def test_gate_fails_on_anything_but_match_or_beat(capsys):
    results = {"rungs": {
        "warm-packet/full": {"verdict": "BEAT by 1"}, "warm-packet/half": {"verdict": "LOSE by 2"}}}
    assert ladder.gate(["warm-packet/full"], results) == 0
    assert ladder.gate(["warm-packet/full", "warm-packet/half"], results) == 1
    assert ladder.gate(["spec-packet/full"], results) == 1  # not run
    assert ladder.gate(["startup/first-bundles"], results) == 1  # placeholder
    assert "FAIL  warm-packet/half" in capsys.readouterr().out


def test_deficiencies_order_losses_by_size_then_missing_native():
    results = {"rungs": {
        "slice/h10-b32-r16/895-vs-880": {"verdict": "LOSE by 4"},
        "slice/h10-b64-r16/895-vs-880": {"verdict": "LOSE by 40"},
        "880-group-packet/full": {"verdict": "NO-NATIVE"},
        "warm-packet/full": {"verdict": "BEAT by 1"}}}
    names = [row[2] for row in ladder.deficiencies(results)]
    assert names.index("slice/h10-b64-r16/895-vs-880") < names.index("slice/h10-b32-r16/895-vs-880")
    assert names.index("slice/h10-b32-r16/895-vs-880") < names.index("880-group-packet/full")
    assert "warm-packet/full" in names  # hand-written: open until the compiler emits it
    assert "spec-packet/full" not in names  # not run: not listed as a defect
