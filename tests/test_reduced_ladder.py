"""Harness logic of scripts/reduced_ladder.py.

Nothing here loads Python OR-Tools in the main pytest process (it segfaults next to scheduler_rs):
the one test that solves runs the rung in a child interpreter (run_isolated) and is deep-tier.
"""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import reduced_ladder as ladder
from scripts.reduced_ladder import Bound, Context, Outcome, Program, RUNGS, Rung, verdict

ROOT = Path(__file__).resolve().parent.parent
FULL_CTX = Context(out=ROOT, machine="full 12/6/2/2/1")
HALF_CTX = Context(out=ROOT, machine="half 6/3/1/1/1")


def _program(cycles, kind="executed", status=""):
    return Program(
        cycles,
        {e: 0 for e in ladder.ENGINES},
        "test",
        cycles_kind=kind,
        solver_status=status,
        caps=dict(ladder.FULL_CAPS),
    )


def _rung(native_kind="compiler", reference_kind="public-tape"):
    return Rung(
        name="t",
        family="t",
        interface="t",
        machine="full 12/6/2/2/1",
        contract="t",
        native_how="t",
        reference_how="t",
        reference_kind=reference_kind,
        native_kind=native_kind,
    )


def test_registry_rungs_are_complete():
    assert RUNGS, "the ladder must register rungs"
    for name, rung in RUNGS.items():
        assert rung.name == name
        assert rung.interface and rung.machine and rung.contract
        assert rung.cost in {"light", "medium", "heavy"}
        assert rung.reference_kind in ladder.REFERENCE_KINDS
        assert rung.native_kind in ladder.NATIVE_KINDS
        assert rung.caps in (ladder.FULL_CAPS, ladder.HALF_CAPS)
        if rung.run is None:
            assert rung.needs, f"placeholder {name} must say what would fill it"
            assert rung.native_kind == "none"


def test_only_compiler_built_natives_are_marked_compiler():
    # The project rule: a rung closes only when the compiler matches. Research synthesizers
    # and hand emitters must never be labelled "compiler".
    for name, rung in RUNGS.items():
        if name.startswith(("warm-packet/", "spec-packet/", "bank-handoff/", "880-group-packet/")):
            assert rung.native_kind == "research-synth", name
        if name.startswith("packet-machine/"):
            assert rung.native_kind == "hand-emitter", name
        if rung.native_kind == "compiler":
            assert (
                name.startswith(("cold/", "public-bank/", "prefix/", "slice/h10-b32-r16/stage1-vs-"))
                or "/generic-vs-" in name
            ), name
        if rung.family == "external":
            assert rung.native_kind == "none", name
        # nwa/*/today-*: compiler ops sliced from the 895 tape and re-timed by a Python CP-SAT solve
        if name.startswith("nwa/") and "/today-vs-" in name:
            assert rung.native_kind == "research-synth", name
        if name.startswith("nwa-loaded/") or (name.startswith("nwa/") and "/rewrite-vs-" in name):
            assert rung.native_kind == "hand-emitter", name


def test_register_refuses_duplicates():
    rung = next(iter(RUNGS.values()))
    with pytest.raises(ValueError):
        ladder.register(rung)


@pytest.mark.parametrize(
    "native, reference, expected",
    [
        (4, 5, "BEAT by 1"),
        (5, 5, "MATCH"),
        (9, 6, "LOSE by 3"),
        (None, 5, "NO-NATIVE"),
        (5, None, "NO-REFERENCE"),
    ],
)
def test_verdict_compares_executed_cycles(native, reference, expected):
    outcome = Outcome(
        native=_program(native) if native is not None else None,
        reference=_program(reference) if reference is not None else None,
    )
    assert verdict(outcome, _rung()) == expected


@pytest.mark.parametrize(
    "native_kind, reference_kind, first_word",
    [
        ("research-synth", "public-tape", "RESEARCH-SYNTH"),
        ("hand-emitter", "public-tape", "HAND-WRITTEN"),
        ("compiler", "serial-control", "CONTROL-ONLY"),
        ("research-synth", "serial-control", "CONTROL-ONLY"),
    ],
)
def test_non_compiler_or_control_verdicts_never_read_as_a_pass(native_kind, reference_kind, first_word):
    text = verdict(Outcome(native=_program(4), reference=_program(5)), _rung(native_kind, reference_kind))
    assert text.split()[0] == first_word and "BEAT by 1" in text
    assert text.split()[0] not in ("MATCH", "BEAT")


def test_slice_reference_never_reads_as_a_pass():
    text = verdict(Outcome(native=_program(4), reference=_program(5)), _rung("compiler", "public-slice"))
    assert text.split()[0] == "SLICE-ONLY" and "BEAT by 1" in text


def test_slice_cache_key_covers_every_input(monkeypatch):
    tape = {"instrs": [{"alu": [["+", 1, 2, 3]]}]}
    key = ladder.slice_cache_key(tape, 2)
    assert key != ladder.slice_cache_key(tape, 4)
    assert key != ladder.slice_cache_key({"instrs": []}, 2)
    monkeypatch.setattr(ladder, "SLICE_CHECK_SEEDS", (1, 2))
    assert key != ladder.slice_cache_key(tape, 2)
    monkeypatch.undo()
    monkeypatch.setattr(ladder, "SLICE_SOURCES", ladder.SLICE_SOURCES[:2])
    assert key != ladder.slice_cache_key(tape, 2)


def test_slice_cache_covers_fixed_solver_settings(monkeypatch):
    tape = {"instrs": [{"alu": [["+", 1, 2, 3]]}], "rounds": 16}
    key = ladder.slice_cache_key(tape, 2)
    assert key != ladder.slice_cache_key(tape | {"rounds": 15}, 2)
    for option, value in [("SLICE_REFERENCE_DTIME", 11.0), ("SLICE_REFERENCE_WORKERS", 2)]:
        with monkeypatch.context() as options:
            options.setattr(ladder, option, value)
            assert key != ladder.slice_cache_key(tape, 2)


def test_slice_program_retains_unknown_even_with_a_checked_fallback(tmp_path):
    row = {
        "check_seeds": [1, 8, 8],
        "traced_inputs": 18,
        "kept_slots": 1,
        "thinned": {"cycles": 1},
        "thinned_bundles": [{"load": [["const", 0, 0]]}],
        "rescheduled": {"cycles": 1},
        "cpsat": {
            "status": "UNKNOWN",
            "stop": "dtime",
            "bound": 0.0,
            "hit_wall_clock": False,
            "deterministic_time": 1.0,
            "budget": 1.0,
            "workers": 1,
        },
    }
    reference = ladder._slice_program(row, "test", 8, ladder.Context(out=tmp_path, cases=8))
    assert reference.cycles == 1
    assert reference.solver_status == "UNKNOWN"
    assert "incumbent none" in reference.note


@pytest.mark.parametrize("status", ["FEASIBLE", "UNKNOWN", "FEASIBLE (incomplete, wall-clock backstop)"])
def test_slice_time_win_against_a_fixed_graph_lower_bound(status):
    rung = _rung(reference_kind="public-slice")
    rung.family = "batch-slice"
    outcome = Outcome(
        native=_program(4, status="FEASIBLE"),
        reference=_program(8, status=status),
        bounds=[ladder.Bound(6, ladder.REFERENCE_FIXED_SLICE, "longest latency path")],
    )
    assert verdict(outcome, rung).startswith("SLICE-ONLY BEAT by at least 2")
    outcome.bounds = [ladder.Bound(4, ladder.REFERENCE_FIXED_SLICE, "longest latency path")]
    assert verdict(outcome, rung).startswith("NOT PROVED")
    outcome.bounds = [ladder.Bound(6, "unrelated graph", "longest latency path")]
    assert verdict(outcome, rung).startswith("NOT PROVED")


def test_slice_retains_analytic_window_bound_when_solver_is_unknown():
    row = {
        "rescheduled": {"issues": dict.fromkeys(ladder.ENGINES, 0) | {"flow": 3}},
        "graph_critical_path": 5,
        "cpsat": {
            "status": "UNKNOWN",
            "bound": 0,
            "capacity_floor": {"bound": 7, "engine": "flow", "side": "tail", "threshold": 4},
        },
    }
    bounds = ladder._slice_bounds(row, "reference")
    assert bounds[-1] == ladder.Bound(7, ladder.REFERENCE_FIXED_SLICE, "flow capacity with tail >= 4")


def test_unpinned_895_tape_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "895.kernel.json"
    path.write_text(json.dumps({"instrs": []}))
    monkeypatch.setattr(ladder, "NATIVE_895", path)
    with pytest.raises(ladder.MissingInput, match="not the pinned 895"):
        ladder.native_895_tape()


def test_unproved_solve_gives_no_verdict():
    outcome = Outcome(native=_program(4, status="FEASIBLE"), reference=_program(5, status="OPTIMAL"))
    assert verdict(outcome, _rung()) == "NOT PROVED (native CP-SAT FEASIBLE)"
    native = Program.from_bundles([{}] * 4, FULL_CTX, "test", solver_status="OPTIMAL", lb_scope="emission")
    outcome = Outcome(native=native, reference=_program(5, status="OPTIMAL"))
    assert verdict(outcome, _rung()) == "BEAT by 1"


def test_archived_compiler_optimum_requires_its_versioned_scope():
    outcome = ladder.asdict(Outcome(native=_program(12, status="OPTIMAL"), reference=_program(13, status="OPTIMAL")))
    native = outcome["native"]
    del native["lb_scope_version"], native["lb_scope"]
    assert verdict(outcome, _rung()).startswith("NOT PROVED")
    assert verdict(outcome, _rung("research-synth")).startswith("RESEARCH-SYNTH BEAT")
    native["lb_scope"] = "emission"
    assert verdict(outcome, _rung()).startswith("NOT PROVED")
    native["lb_scope_version"] = 1
    assert verdict(outcome, _rung()) == "BEAT by 1"
    native["lb_scope"] = "local_window"
    assert verdict(outcome, _rung()).startswith("NOT PROVED")
    native["solver_status"] = ""
    assert verdict(outcome, _rung()) == "BEAT by 1"


def test_saved_result_without_solver_status_is_not_proved():
    # results.json entries from before solver_status existed must not count as proved
    native = ladder.asdict(_program(4))
    reference = ladder.asdict(_program(5))
    del native["solver_status"]
    assert verdict({"native": native, "reference": reference}, _rung()) == (
        "NOT PROVED (native solver status not recorded)"
    )


def test_uncompacted_reference_span_is_never_compared():
    outcome = Outcome(native=_program(3), reference=_program(9, "uncompacted-span"))
    assert verdict(outcome, _rung()) == "NO-REFERENCE"


def test_from_bundles_checks_the_rung_machine():
    bundles = [{"load": [("vload", 0, 1), ("vload", 8, 2)], "alu": [("+", 1, 2, 3)]}, {"debug": [("x",)]}]
    program = Program.from_bundles(bundles, FULL_CTX, "test")
    assert program.cycles == 2 and program.issues["load"] == 2 and program.issues["alu"] == 1
    assert program.caps == ladder.FULL_CAPS
    with pytest.raises(ladder.CapacityError):
        Program.from_bundles(bundles, HALF_CTX, "test")
    with pytest.raises(ValueError):
        Program.from_bundles(bundles, FULL_CTX, "test", cycles=3)


def test_harness_refuses_programs_not_checked_against_the_rung_machine():
    half = next(r for r in RUNGS.values() if r.machine.startswith("half") and r.native_kind != "none")
    unchecked = Program(5, {e: 0 for e in ladder.ENGINES}, "test")
    with pytest.raises(ladder.CapacityError):
        ladder.check_outcome(Outcome(native=unchecked), half)
    full_checked = _program(5)  # checked against the full widths, not the rung's half widths
    with pytest.raises(ladder.CapacityError):
        ladder.check_outcome(Outcome(native=full_checked), half)
    ok = Program.from_bundles([{"load": [("vload", 0, 1)]}], HALF_CTX, "test")
    ladder.check_outcome(Outcome(native=ok), half)


def test_missing_public_tape_is_reported_not_raised(tmp_path, monkeypatch):
    loaded_before = "ortools.sat.python.cp_model" in sys.modules
    monkeypatch.setattr(ladder, "PUBLIC", tmp_path)
    result = ladder.run_child("warm-packet/full", Context(out=tmp_path, cases=1))
    assert result["status"] == "missing-input"
    assert "public_kernel_archive fetch 880" in result["error"]
    if not loaded_before:
        assert "ortools.sat.python.cp_model" not in sys.modules, "the tape check must precede any solve"


def test_child_refuses_python_optimize(tmp_path):
    proc = subprocess.run(
        [
            sys.executable,
            "-O",
            "-m",
            "scripts.reduced_ladder",
            "--child",
            "warm-packet/full",
            "--out",
            str(tmp_path),
            "--child-result",
            str(tmp_path / "r.json"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode != 0 and "PYTHONOPTIMIZE" in proc.stderr
    assert not (tmp_path / "r.json").exists()


def test_rung_selection_is_explicit():
    with pytest.raises(SystemExit):
        ladder.main(["--rung", "startup/first-bundles"])  # a placeholder has nothing to run
    with pytest.raises(SystemExit):
        ladder.main(["--rung", "warm-packet/full", "--family", "cold-kernel"])


@pytest.mark.deep
def test_semantic_rung_runs_and_checks(tmp_path):
    # CP-SAT solve (1 worker, 10 s cap), in a child interpreter.
    result = ladder.run_isolated("bank-handoff/full", Context(out=tmp_path, cases=4))
    assert result["status"] == "ok", result["error"]
    assert result["verdict"] == "NO-REFERENCE"
    native = result["outcome"]["native"]
    assert native["caps"] == ladder.FULL_CAPS
    assert native["solver_status"] == "OPTIMAL"
    assert native["cycles"] >= result["outcome"]["bounds"][0]["cycles"]
    assert sum(native["issues"].values()) > 0


def _entry(outcome, revision, verdict_text="NO-REFERENCE"):
    return {
        "status": "ok",
        "verdict": verdict_text,
        "error": "",
        "cases": 4,
        "revision": revision,
        "outcome": json.loads(json.dumps(ladder.asdict(outcome))),
    }


def test_markdown_and_doc_from_saved_results(tmp_path):
    results = {
        "rungs": {
            "bank-handoff/full": _entry(
                Outcome(native=_program(5), bounds=[Bound(5, "native lowering family", "CP-SAT OPTIMAL")]), "abc"
            ),
            "warm-packet/full": _entry(Outcome(native=_program(4), reference=_program(5)), "def", "BEAT by 1"),
        }
    }
    table = ladder.markdown_table(results)
    assert (
        "| `bank-handoff/full` | W1 | full | research-synth | 5 | — | NO-REFERENCE | 0 | "
        "≥5 (native lowering family; CP-SAT OPTIMAL)"
    ) in table
    # the saved "BEAT by 1" is re-rendered from the registry: a research synthesizer never reads as a pass
    assert "| RESEARCH-SYNTH BEAT by 1 (native is research-synth, not the compiler) |" in table
    assert "`abc` (4 cases)" in table and "`def` (4 cases)" in table
    assert "PLACEHOLDER" in table and "not run at this revision (needs a scheduler_rs build)" in table
    doc = tmp_path / "ladder.md"
    ladder.write_doc(doc, results)
    text = doc.read_text()
    assert text.startswith("# Reduced reference ladder") and "## Rungs" in text
    assert "Revisions in this table: `abc`, `def`." in text
    assert f"**2 of {sum(r.run is not None for r in RUNGS.values())} runnable rungs were run" in text
    assert ladder.check_doc(text) == []
    assert ladder.check_doc(text.replace("research-synth): scripts/research/blind", "x): blind", 1))


def test_committed_doc_matches_registry():
    problems = ladder.check_doc((ROOT / "docs" / "research" / "reduced-ladder.md").read_text())
    assert problems == [], problems


def _ok(native, reference, revision="r1"):
    return _entry(Outcome(native=_program(native), reference=_program(reference)), revision)


def test_gate_fails_on_anything_but_match_or_beat(capsys):
    a, b = "slice/h10-b32-r16/generic-vs-880", "slice/h10-b64-r16/generic-vs-880"  # compiler-built natives
    c = "public-bank/h6-b8/scratch"
    results = {
        "rungs": {
            a: _ok(4, 5),
            b: _ok(7, 5),
            "warm-packet/full": _ok(4, 5),
            c: _ok(4, 5),
        }
    }
    assert ladder.gate([a], results, revision="r1") == 1  # SLICE-ONLY: a slice reference never passes by default
    assert ladder.gate([b], results, revision="r1") == 1
    assert ladder.gate(["warm-packet/full"], results, revision="r1") == 1  # RESEARCH-SYNTH BEAT
    assert ladder.gate([c], results, revision="r1") == 1  # CONTROL-ONLY BEAT
    assert ladder.gate(["spec-packet/full"], results, revision="r1") == 1  # not run
    assert ladder.gate(["startup/first-bundles"], results, revision="r1") == 1  # placeholder
    out = capsys.readouterr().out
    assert f"FAIL  {b}" in out and "FAIL  warm-packet/full" in out


def test_gate_passes_only_fresh_compiler_results(monkeypatch, capsys):
    rung = Rung(
        name="t/compiler",
        family="t",
        interface="t",
        machine="full 12/6/2/2/1",
        contract="t",
        native_how="t",
        reference_how="t",
        reference_kind="public-tape",
        native_kind="compiler",
        run=lambda ctx: Outcome(),
    )
    monkeypatch.setitem(RUNGS, rung.name, rung)
    fresh = {"rungs": {rung.name: _ok(4, 5, "r1")}}
    assert ladder.gate([rung.name], fresh, revision="r1") == 0
    assert ladder.gate([rung.name], fresh, revision="r2") == 1  # measured at another revision
    assert ladder.gate([rung.name], fresh, revision="r1+dirty") == 1  # uncommitted changes
    bare = {"rungs": {rung.name: {"verdict": "BEAT by 1"}}}  # no outcome: never trusted
    assert ladder.gate([rung.name], bare, revision="r1") == 1
    assert "STALE (measured at r1, HEAD is r2)" in capsys.readouterr().out


def test_deficiencies_order_losses_by_size_then_missing_native():
    results = {
        "rungs": {
            "slice/h10-b32-r16/895-vs-880": _ok(9, 5),
            "slice/h10-b64-r16/895-vs-880": _ok(45, 5),
            "880-group-packet/full": _entry(Outcome(reference=_program(6)), "r1"),
            "warm-packet/full": _ok(4, 5),
        }
    }
    rows = {row[2]: row for row in ladder.deficiencies(results)}
    names = sorted(rows, key=lambda n: rows[n][:2])
    assert names.index("slice/h10-b64-r16/895-vs-880") < names.index("slice/h10-b32-r16/895-vs-880")
    assert names.index("slice/h10-b32-r16/895-vs-880") < names.index("880-group-packet/full")
    assert rows["warm-packet/full"][0] == 3  # hand-written: open until the compiler emits it
    assert rows["spec-packet/full"][4] == "unknown (not run at this revision)"  # not run: listed, not silent
    assert rows["cold/h4-b32-r5/native-base"][4] == "unknown (not run at this revision)"


def test_every_rung_has_an_owner():
    assert all(rung.owner != "unassigned" for rung in RUNGS.values()), [
        n for n, r in RUNGS.items() if r.owner == "unassigned"
    ]


def test_whole_kernel_rungs_declare_a_memory_contract():
    """Every whole-kernel rung names the memory contract it is checked under (a valid, canonical
    MemoryContract name); fragment rungs keep their FragmentMemory interface in `contract`; every
    family is classified, so a new family cannot skip the field silently."""
    from solver.memory_contract import MemoryContract

    families = ladder.WHOLE_KERNEL_FAMILIES | ladder.FRAGMENT_FAMILIES | ladder.EXTERNAL_FAMILIES
    for rung in ladder.RUNGS.values():
        assert rung.family in families, rung.name
        if rung.family in ladder.WHOLE_KERNEL_FAMILIES:
            assert MemoryContract.parse(rung.memory_contract).name == rung.memory_contract
        elif rung.family in ladder.FRAGMENT_FAMILIES:
            assert rung.memory_contract is None, rung.name

    def make(**kw):
        base = dict(
            name="t/contract",
            family="cold-kernel",
            interface="t",
            machine="full 12/6/2/2/1",
            contract="t",
            memory_contract="frame-preserving",
            native_how="t",
            reference_how="t",
            reference_kind="none",
            native_kind="none",
        )
        return ladder.Rung(**(base | kw))

    for bad, match in (
        (dict(memory_contract="frame-preserving,tree=may-overwrite,header=may-overwrite"), "is spelled"),
        (dict(memory_contract=None), "names its memory contract"),
        (dict(family="warm-fragment"), "FragmentMemory"),
        (dict(family="new-family"), "none of"),
    ):
        with pytest.raises(ValueError, match=match):
            ladder.register(make(**bad))


def test_native_cpsat_flags_and_overrides_agree_with_the_generator(monkeypatch):
    import argparse

    scheduler_rs = pytest.importorskip("scheduler_rs")
    if not hasattr(scheduler_rs, "optional_constraint_group_names"):
        pytest.skip("needs the built scheduler_rs extension (the parser asks it for constraint group names)")
    from kernel_build_args import add_kernel_build_args, args_to_build_kwargs

    monkeypatch.setenv("CPSAT_DISABLE_OPTIONAL_CONSTRAINTS", "capacity_load")
    solver = ladder.NativeCpsat(dtime=5.0)
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    parsed = vars(parser.parse_known_args(solver.generator_flags())[0])
    for key, value in solver.build_overrides().items():
        if key != "use_greedy":
            assert parsed[key] == value, key
    assert solver.disable == "" and solver.build_overrides()["disable_cpsat_constraints"] == ""
    args = parser.parse_known_args(solver.generator_flags())[0]
    assert args_to_build_kwargs(args, use_git_sha=False)["optional_constraint_groups_to_disable"] == []
    kwargs = args_to_build_kwargs(use_git_sha=False, **solver.build_overrides())
    assert kwargs["optional_constraint_groups_to_disable"] == []
    ambient = args_to_build_kwargs(use_git_sha=False)["optional_constraint_groups_to_disable"]
    assert [group.name for group in ambient] == ["capacity_load"]
    # A non-empty set travels to the generator unchanged.
    some = ladder.NativeCpsat(dtime=5.0, disable="capacity_valu")
    parsed = vars(parser.parse_known_args(some.generator_flags())[0])
    assert parsed["disable_cpsat_constraints"] == some.build_overrides()["disable_cpsat_constraints"]


def test_native_cpsat_status_needs_the_bound_to_meet_the_makespan():
    ctx = Context(out=ROOT, native_cpsat=ladder.NativeCpsat(dtime=1.0))
    assert ladder.native_cpsat_result(ctx, 40, 40, lb_scope="emission")[0] == "OPTIMAL"
    assert ladder.native_cpsat_result(ctx, 40, 40)[0].startswith("PROOF UNVERIFIED")
    assert ladder.native_cpsat_result(ctx, 41, 38)[0].startswith("FEASIBLE")
    assert ladder.native_cpsat_result(Context(out=ROOT), 41, 38) == ("", [], "")
    _, bounds, _ = ladder.native_cpsat_result(ctx, 48, 48, lb_scope="greedy_alap_restricted")
    assert bounds[0].applies_to == "native op graph with hint-relative deadlines"


def test_archived_solver_bound_does_not_reenter_markdown_or_gap(monkeypatch):
    rung = _rung()
    rung.run = lambda ctx: Outcome()
    monkeypatch.setitem(RUNGS, rung.name, rung)
    outcome = Outcome(
        native=_program(12, status="OPTIMAL"),
        reference=_program(13, status="OPTIMAL"),
        bounds=[
            Bound(12, "native op graph (this emission; CP-SAT model)", "CP-SAT OPTIMAL"),
            Bound(10, "native op multiset", "capacity floor"),
            Bound(9, "interface", "dependency path"),
            Bound(13, "reference fixed DAG", "CP-SAT OPTIMAL"),
        ],
    )
    entry = _entry(outcome, "abc")
    native = entry["outcome"]["native"]
    del native["lb_scope"], native["lb_scope_version"]
    results = {"rungs": {rung.name: entry}}
    row = ladder.markdown_table(results, [rung.name]).splitlines()[-1]
    assert "| 12 | 13 | NOT PROVED (native CP-SAT proof scope unverified) | 2 |" in row
    assert "≥12" not in row
    assert "≥10 (native op multiset; capacity floor)" in row
    assert "≥9 (interface; dependency path)" in row
    assert "≥13 (reference fixed DAG; CP-SAT OPTIMAL)" in row
    assert ladder.native_minus_bound(native, entry["outcome"]["bounds"]) == "2"
    native.update(lb_scope="emission", lb_scope_version=1)
    current = ladder.markdown_table(results, [rung.name]).splitlines()[-1]
    assert "| BEAT by 1 | 0 | ≥12 (native op graph" in current


def test_reduced_refine_cache_validates_shape_before_replay(tmp_path, monkeypatch):
    from solver.count_bounds import replay

    monkeypatch.setattr(ladder, "git_revision", lambda: "test-head")
    calls = []
    samples = []
    shape = {"forest_height": 10, "batch_size": 32, "rounds": 16}
    kernel = {"instrs": [{"load": [["const", 0, 1]]}], "values_only": True, **shape}
    plan = shape | {"execution_contract": "graded", "values_only": True}

    def build(cmd, *, cwd, capture_output, text):
        calls.append(cmd)
        assert cmd[1:4] == ["-m", "scripts.emission_structure", "refine"]
        assert cmd[cmd.index("--batch-size") + 1] == "32"
        assert cmd[cmd.index("--budget") + 1] == "4"
        Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps({"build_options": plan}))
        Path(cmd[cmd.index("--save-kernel") + 1]).write_text(json.dumps(kernel))
        return subprocess.CompletedProcess(cmd, 0, stdout="Validated test", stderr="")

    def verify(record, *, seeds):
        samples.append(seeds)
        assert record == kernel
        return {"cycles": 17}

    monkeypatch.setattr(ladder.subprocess, "run", build)
    monkeypatch.setattr(replay, "simulate_samples", verify)
    expected = {"cycles": 17, "instrs": kernel["instrs"], "budget": 4}
    assert ladder.native_stage1_row(32, str(tmp_path)) == expected
    assert ladder.native_stage1_row(32, str(tmp_path)) == expected
    assert len(calls) == 1 and samples == [(123, 9241), (123, 9241)]

    cache = tmp_path / "stage1" / "test-head" / "b32-budget4" / "verified"
    (cache / "kernel.json").write_text(json.dumps(kernel | {"batch_size": 256}))
    with pytest.raises(ValueError, match="requested values-only h10/b32/r16 kernel"):
        ladder.native_stage1_row(32, str(tmp_path))
    (cache / "kernel.json").write_text(json.dumps(kernel))
    (cache / "plan.json").write_text(json.dumps({"build_options": plan | {"rounds": 15}}))
    with pytest.raises(ValueError, match="requested h10/b32/r16 plan"):
        ladder.native_stage1_row(32, str(tmp_path))
    (cache / "plan.json").write_text(json.dumps({"build_options": plan | {"execution_contract": "per-yield"}}))
    with pytest.raises(ValueError, match="does not describe a graded values-only plan"):
        ladder.native_stage1_row(32, str(tmp_path))
    (cache / "plan.json").write_text(json.dumps({"build_options": plan | {"values_only": False}}))
    with pytest.raises(ValueError, match="does not describe a graded values-only plan"):
        ladder.native_stage1_row(32, str(tmp_path))
    assert len(samples) == 2


def test_reduced_refine_keeps_generations_separate(tmp_path, monkeypatch):
    from solver.count_bounds import replay

    revision = "test-head"
    monkeypatch.setattr(ladder, "git_revision", lambda: revision)
    shape = {"forest_height": 10, "batch_size": 32, "rounds": 16, "values_only": True}
    plan = {"build_options": shape | {"execution_contract": "graded"}}
    requests = []

    def build(cmd, *, cwd, capture_output, text):
        kernel = Path(cmd[cmd.index("--save-kernel") + 1])
        output_plan = Path(cmd[cmd.index("--out") + 1])
        requests.append(kernel.parent)
        kernel.write_text(json.dumps(shape | {"instrs": [{"load": [["const", 0, len(requests)]]}]}))
        if len(requests) == 1:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="interrupted after saving kernel")
        output_plan.write_text(json.dumps(plan))
        return subprocess.CompletedProcess(cmd, 0, stdout="Validated test", stderr="")

    monkeypatch.setattr(ladder.subprocess, "run", build)
    monkeypatch.setattr(
        replay, "simulate_samples", lambda kernel, **kwargs: {"cycles": kernel["instrs"][0]["load"][0][2]}
    )

    base = tmp_path / "stage1"
    legacy = base / revision / "b32-budget4"
    legacy.mkdir(parents=True)
    (legacy / "plan.json").write_text("an old partial plan")
    with pytest.raises(RuntimeError, match="interrupted after saving kernel"):
        ladder.native_stage1_row(32, str(tmp_path))
    assert not (legacy / "verified").exists()
    assert not list(legacy.glob(".refine-*"))

    assert ladder.native_stage1_row(32, str(tmp_path))["cycles"] == 2
    assert (legacy / "plan.json").read_text() == "an old partial plan"
    assert (legacy / "verified" / "kernel.json").is_file()
    assert ladder.native_stage1_row(32, str(tmp_path))["cycles"] == 2

    revision = "test-head+dirty"
    stale = base / revision / "b32-budget4" / "verified"
    stale.mkdir(parents=True)
    (stale / "plan.json").write_text("do not reuse an old dirty plan")
    assert ladder.native_stage1_row(32, str(tmp_path))["cycles"] == 3
    assert ladder.native_stage1_row(32, str(tmp_path))["cycles"] == 4
    assert len(set(requests)) == 4
    assert (stale / "plan.json").read_text() == "do not reuse an old dirty plan"
