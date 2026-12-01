"""Reduced reference ladder: one scoreboard of native-vs-reference rungs.

    uv run python -m scripts.reduced_ladder --list
    uv run python -m scripts.reduced_ladder [--rung NAME ...] [--family F] [--include-heavy]
    uv run python -m scripts.reduced_ladder --markdown          # table from the saved results
    uv run python -m scripts.reduced_ladder --write-doc docs/research/reduced-ladder.md

A rung fixes one interface (a semantic function with its ports, or a reduced
whole-kernel shape), one machine (issue widths) and one contract. It names how
the native program and the reference program are produced, runs both, checks
both against the rung's reference semantics and reports cycles and issue
counts. Its verdict compares only executed, compacted programs on that same
interface:

    MATCH, BEAT by N, LOSE by N   native vs reference cycles
    NO-REFERENCE                  no reference program on this interface (yet)
    NO-NATIVE                     no native program on this interface (yet)

A cycle count is the length of one executed program on the sampled inputs, not
a bound. Bounds are reported separately, each with the graph or lowering family
it covers (a CP-SAT lower bound on the reference's fixed graph says nothing
about the interface).

Each rung runs in its own subprocess (the native extension and Python OR-Tools
must not share a process), and results are merged into
artifacts/reduced-ladder/results.json. Adding a rung: write a function
``run(ctx) -> Outcome`` and call ``register(Rung(...))``; see the skill
.cursor/skills/use-reduced-ladder/SKILL.md.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ENGINES = ("alu", "valu", "load", "store", "flow")
FULL_CAPS = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
HALF_CAPS = {"alu": 6, "valu": 3, "load": 1, "store": 1, "flow": 1}
DEFAULT_OUT = ROOT / "artifacts" / "reduced-ladder"
PUBLIC = ROOT / "artifacts" / "public-kernels"


# ============================================================================
# Rung API (keep small and stable: other streams add rungs and cite rows)
# ============================================================================

@dataclass
class Program:
    """One executed side of a rung."""

    cycles: int | None
    issues: dict[str, int]
    checked: str  # what was executed and compared, on which inputs
    cycles_kind: str = "executed"  # "executed" (a compact program) or "uncompacted-span"
    note: str = ""


@dataclass
class Bound:
    """A proved lower bound, always with the thing it bounds."""

    cycles: int
    applies_to: str  # e.g. "native lowering family", "reference fixed DAG", "interface"
    how: str


@dataclass
class Outcome:
    native: Program | None = None
    reference: Program | None = None
    bounds: list[Bound] = field(default_factory=list)
    note: str = ""


@dataclass
class Rung:
    name: str
    family: str
    interface: str  # what function / shape both sides implement
    machine: str  # "full 12/6/2/2/1" or "half 6/3/1/1/1"
    contract: str  # memory / output contract both sides are checked against
    native_how: str
    reference_how: str
    reference_kind: str  # public-tape | public-motif | semantic-spec | serial-control | none
    run: Callable[["Context"], Outcome] | None = None
    cost: str = "light"  # light (seconds) | medium (native builds / CP-SAT < 1 min) | heavy
    needs: str = ""  # for placeholders: what would fill the missing side
    doc: str = ""
    # Gate bookkeeping (WORKER_RULES: every LOSE / NO-NATIVE rung is a tracked defect).
    owner: str = "W1"
    # compiler (what generate_ssa_kernel emits at this shape) | spec-inferred (a research lowering
    # derived from a spec, not the compiler) | hand-written | none
    native_kind: str = "compiler"
    fix: str = ""  # the optimisation known to close the defect, if any
    fix_state: str = "not started"  # not started | hand-written match | compiler emits it | landed
    reported: str = ""  # external rungs: the owner's reported verdict and where (not run here)


FIX_STATES = ("not started", "hand-written match", "compiler emits it", "landed")
PASSING = ("MATCH", "BEAT")


@dataclass
class Context:
    out: Path
    cases: int = 256


RUNGS: dict[str, Rung] = {}


def register(rung: Rung) -> Rung:
    if rung.name in RUNGS:
        raise ValueError(f"duplicate rung {rung.name}")
    RUNGS[rung.name] = rung
    return rung


def issue_counts(bundles) -> dict[str, int]:
    counts = Counter()
    for bundle in bundles:
        for engine, slots in bundle.items():
            counts[engine] += len(slots)
    return {engine: counts[engine] for engine in ENGINES}


def verdict(outcome: Outcome | None, rung: Rung) -> str:
    native = outcome.native if outcome else None
    reference = outcome.reference if outcome else None
    if native is None or native.cycles is None or native.cycles_kind != "executed":
        return "NO-NATIVE"
    if reference is None or reference.cycles is None or reference.cycles_kind != "executed":
        return "NO-REFERENCE"
    delta = native.cycles - reference.cycles
    if delta == 0:
        return "MATCH"
    return f"BEAT by {-delta}" if delta < 0 else f"LOSE by {delta}"


def placeholder_outcome(rung: Rung) -> str:
    if rung.reference_kind == "none":
        return "NO-REFERENCE"
    return "NO-NATIVE"


def public_tape(n: int) -> Path:
    path = PUBLIC / f"{n}.kernel.json"
    if not path.exists():
        raise MissingInput(f"{path} absent: run "
                           f"`uv run python -m scripts.public_kernel_archive fetch {n}` (see "
                           "docs/research/public-kernels/README.md)")
    return path


class MissingInput(RuntimeError):
    """A rung input (e.g. a public tape) is not in this checkout."""


# ============================================================================
# Warm fragments (docs/research/blind-reduced-kernel.md, warm-reference-comparison.md)
# ============================================================================

WARM_INTERFACE = ("4 pointers P, 4 states S, 4 Boolean B (scratch) -> X=S^mem[P+2], C=mem[P+B]; "
                  "memory read-only; 39-word compact scratch")


def _warm_packet(profile: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research import blind_reduced_kernel as blind
        from scripts.research.compare_warm_reference import check_case, programs
        from scripts.research.literal_fragment import FULL, HALF, sample

        caps = FULL if profile == "full" else HALF
        donor_path = public_tape(880)
        fragment, ports, code = programs(donor_path, caps, profile)
        for seed in range(ctx.cases):
            entry, memory = sample("warm-word", fragment.inputs, seed)
            check_case(fragment, ports, code, entry, memory, seed)
        checked = (f"scratch outputs vs oracle and literal reference, FragmentMemory frame and read "
                   f"footprint, {ctx.cases} sampled entry states x 2 memory images")
        result, _ = blind.schedule(blind.warm_packet(), caps, 10, workers=1)
        return Outcome(
            native=Program(len(code["optimized"]), issue_counts(code["optimized"]), checked,
                           note="blind_reduced_kernel optimized lowering, compact 39-word layout"),
            reference=Program(len(code["donor"]), issue_counts(code["donor"]), checked,
                              note="880 group-0 even-lane donor ops, CP-SAT retimed (optimal for its DAG)"),
            bounds=[Bound(result["lower"], "native lowering family (blind_reduced_kernel forms)",
                          f"CP-SAT {result['status']}")],
        )
    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(Rung(
        name=f"warm-packet/{_profile}", family="warm-fragment", interface=WARM_INTERFACE, machine=_caps,
        contract="FragmentMemory: memory immutable, scratch outputs at fixed ports",
        native_how="scripts/research/blind_reduced_kernel.py (hand-modelled forms, CP-SAT)",
        reference_how="880 donor fragment (reduced_880_even.json) retimed by CP-SAT, compacted to 39 words",
        reference_kind="public-tape", run=_warm_packet(_profile), cost="light",
        doc="docs/research/warm-reference-comparison.md"))


def _spec_packet(profile: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research.compare_warm_reference import check_case, donor_program
        from scripts.research.literal_fragment import FULL, HALF, replay_case, sample, warm_memory, warm_word
        from scripts.research.spec_packet_choice import compile_choices

        caps = FULL if profile == "full" else HALF
        fragment, ports, size = warm_word()
        result, program = compile_choices(fragment, ports, warm_memory(ports), size, caps,
                                          boolean_inputs=frozenset(f"b{lane}" for lane in range(4)),
                                          allow_packet=True)
        if program is None:
            raise RuntimeError(f"spec packet inference failed: {result}")
        donor = donor_program(public_tape(880), caps)
        for seed in range(ctx.cases):
            entry, memory = sample("warm-word", fragment.inputs, seed)
            replay_case(fragment, program, ports, size, entry, memory, benchmark="warm-word", seed=seed)
            check_case(fragment, ports, {"donor": donor}, entry, memory, seed)
        checked = f"replay vs literal scalar reference and oracle, {ctx.cases} sampled entry states"
        return Outcome(
            native=Program(len(program), issue_counts(program), checked,
                           note="packet reads inferred from the scalar Fragment + FragmentMemory spec"),
            reference=Program(len(donor), issue_counts(donor), checked, note="880 donor fragment, retimed"),
            bounds=[Bound(result["lower"], "native lowering family (inferred choices)",
                          f"CP-SAT {result['status']}")],
        )
    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(Rung(
        name=f"spec-packet/{_profile}", family="warm-fragment", interface=WARM_INTERFACE, machine=_caps,
        contract="FragmentMemory: memory immutable, scratch outputs at fixed ports",
        native_how="scripts/research/spec_packet_choice.py (choices inferred from a scalar spec)",
        reference_how="880 donor fragment retimed (as warm-packet)", reference_kind="public-tape",
        run=_spec_packet(_profile), doc="docs/research/spec-packet-choice.md"))


def _group_packet(profile: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research.reduced_exact import BASE, HALF, bundles, check, extract, solve
        from scripts.public_kernel_archive import verify_program

        caps = BASE if profile == "full" else HALF
        data = json.loads(public_tape(880).read_text())
        spec = json.loads((ROOT / "scripts/research/reduced_880_group.json").read_text())
        verify_program(data, {"program_sha256": spec["program_sha256"]})
        ops, edges = extract(data["instrs"], spec)
        solved = solve(ops, edges, caps, 30)
        seeds = min(ctx.cases, 128)
        check(ops, spec, solved, caps, seeds)
        program = bundles(ops, solved["times"])
        from scripts.research.group_packet_native import build as native_build

        native = native_build(profile, cases=ctx.cases)
        return Outcome(
            native=Program(native["cycles"], native["issues"],
                           f"replay vs the literal scalar spec and the FragmentMemory frame (reads inside the "
                           f"declared words, no writes), {native['cases']} sampled entry states incl. aliasing",
                           note=f"spec-inferred packets (scripts/research/group_packet_native.py), {native['packets']} "
                                f"packets; literal lowering {native['literal_cycles']} cycles"),
            reference=Program(solved["upper_bound"], issue_counts(program),
                              f"donor-vs-retimed scratch and memory equality + 880-full-packet oracle, {seeds} seeds",
                              note="880 group-0 ops (8 packet loads, 8 root XORs, 2 vselects), retimed"),
            bounds=[Bound(solved["lower_bound"], "reference fixed DAG", f"CP-SAT {solved['status']}"),
                    Bound(native["lower"], "native lowering family (inferred choices)", f"CP-SAT {native['status']}")],
        )
    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(Rung(
        name=f"880-group-packet/{_profile}", family="warm-fragment",
        interface="8 pointers, 8 states, 8 Booleans -> X=S^mem[P+2] (8 lanes), C=mem[P+B] (8 lanes); memory read-only",
        machine=_caps, contract="memory immutable; observables at the donor's scratch words",
        native_how="scripts/research/group_packet_native.py: the 8-lane scalar spec lowered by spec_packet_choice",
        reference_how="scripts/research/reduced_exact.py on reduced_880_group.json", reference_kind="public-tape",
        run=_group_packet(_profile),
        doc="docs/research/reduced-exact-packet.md"))


def _bank_handoff(ctx: Context) -> Outcome:
    from scripts.research import blind_reduced_kernel as blind
    from scripts.research.literal_fragment import FULL

    result = blind.run("bank-handoff", "full", 30, ctx.cases, workers=1)
    if "cycles" not in result:
        raise RuntimeError(f"bank-handoff did not place: {result}")
    return Outcome(native=Program(result["cycles"], result["issues"],
                                  f"routed XOR and cover store vs semantic oracle, {ctx.cases} cases"),
                   bounds=[Bound(result["lower"], "native lowering family", f"CP-SAT {result['status']}")])


register(Rung(
    name="bank-handoff/full", family="warm-fragment",
    interface="X = H ^ (H&1 ? R : L) over 8 lanes; optional cover store of Q at B-1+(H0&1)",
    machine="full 12/6/2/2/1", contract="FragmentMemory with one writable cover window",
    native_how="scripts/research/blind_reduced_kernel.py --benchmark bank-handoff",
    reference_how="none: the 861 cut has different live-ins and frame (no donor timing)",
    reference_kind="none", run=_bank_handoff,
    needs="reference: a public D5->D6 fragment re-cut to this interface", doc="docs/research/blind-reduced-kernel.md"))


# ============================================================================
# Public reference-only fragments (no native yet)
# ============================================================================

def _kiet865_group0(ctx: Context) -> Outcome:
    from scripts.research.kiet865_child_window import verify_child_window

    instrs = json.loads(public_tape(865).read_bytes())["instrs"]
    rows = [verify_child_window(instrs, seed) for seed in (1, 123, 9241)]
    issues = rows[0]["issues"]
    issues = {engine: issues.get(engine, 0) for engine in ENGINES}
    span = rows[0]["occupied_original_ticks"]
    return Outcome(reference=Program(
        span, issues, "retained slots replayed warm vs independent frozen traversal, seeds 1/123/9241",
        cycles_kind="uncompacted-span",
        note=f"{span} occupied ticks of PCs {rows[0]['first_pc']}-{rows[0]['last_pc']}; not compacted"))


register(Rung(
    name="kiet865-d5d6-group0", family="public-fragment",
    interface="865 group 0 D5/D6 child window: packet VLOADs + VSELECTs -> hash-input mixes (no stores)",
    machine="full 12/6/2/2/1", contract="read-only; mixes vs frozen reference traversal",
    native_how="MISSING (W5)", reference_how="scripts/research/kiet865_child_window.py on the 865 tape",
    reference_kind="public-tape", run=_kiet865_group0, cost="light",
    needs="native: a 4-word-record D5/D6 lowering for the same live-ins; reference: a compacted (retimed) window",
    doc="docs/research/kiet865-deep-cut.md"))


def _p861_slice(preset: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research.public_reference_reducer import PRESETS, reduce_seed, replay

        tape = json.loads(public_tape(861).read_text())
        seeds = range(min(ctx.cases, 8))
        cases = [reduce_seed(tape, PRESETS[preset], seed) for seed in seeds]
        for case in cases:
            replay(case)
        instrs = cases[0]["kernel"]["instrs"]
        return Outcome(reference=Program(
            len(instrs), issue_counts(instrs),
            f"reduced replay vs donor trace and reference mix, seeds 0..{len(cases) - 1}",
            cycles_kind="uncompacted-span", note="retained physical bundles of the 861 tape, not compacted"))
    return run


for _preset in ("d5-d6-group0", "d5-d6-group1-tail"):
    register(Rung(
        name=f"861-{_preset}", family="public-fragment",
        interface=f"861 physical cut {_preset}: exported scratch/memory live-ins -> hash-input mix",
        machine="full 12/6/2/2/1", contract="donor-derived boundary (physical ABI of the 861)",
        native_how="MISSING (W5)", reference_how="scripts/research/public_reference_reducer.py reduce/replay",
        reference_kind="public-tape", run=_p861_slice(_preset),
        needs="native: lowering on the same exported boundary; reference: a compacted retiming",
        doc="docs/research/public-861-reference-reducer.md"))


# ============================================================================
# Cold reduced whole kernels, native only so far (docs/research/reduced-full-kernels.md)
# ============================================================================

COLD_SHAPES = ((4, 32, 5), (6, 32, 7), (6, 64, 7), (8, 32, 9), (8, 64, 9), (8, 128, 9))


def _cold_native(height: int, batch: int, rounds: int, mode: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research.reduced_full_kernels import run as build

        out = ctx.out / "reduced-full"
        out.mkdir(parents=True, exist_ok=True)
        row = build(out, height, batch, rounds, mode)
        if row["status"] != "ok":
            return Outcome(note=f"native refused: {row.get('last_error')}")
        return Outcome(native=Program(
            row["cycles"], {e: row["slots"][e] for e in ENGINES},
            "PROVED (dataflow replay) + PASSED (values only); both layouts, seeds 123/9241, frame outside index",
            note=f"greedy; allocated scratch {row['allocated_scratch_words']}"))
    return run


for (_h, _b, _r) in COLD_SHAPES:
    for _mode in ("base", "packet"):
        register(Rung(
            name=f"cold/h{_h}-b{_b}-r{_r}/native-{_mode}", family="cold-kernel",
            interface=f"cold root-start kernel h{_h}/b{_b}/r{_r}: raw tree, zero indices, values -> final values",
            machine="full 12/6/2/2/1", contract="graded values-only (both header layouts, frame outside index)",
            native_how=f"generate_ssa_kernel.py --use-greedy, reduced_full_kernels mode {_mode}",
            reference_how="none: public builders assert h10/b256/r16 (880, 865) or are fixed tapes (861, 864)",
            reference_kind="none", run=_cold_native(_h, _b, _r, _mode), cost="medium",
            needs="reference: a public-style (880/864 motif) cold emitter at this shape",
            doc="docs/research/reduced-full-kernels.md"))


def _packet_machine(height: int, batch: int, profile: str, overlap: bool):
    def run(ctx: Context) -> Outcome:
        from scripts.research.reduced_packet_machine import HALF, STANDARD, run as build

        caps = STANDARD if profile == "standard" else HALF
        row, _ = build(height, batch, overlap, caps, (1, 7, 123, 9241))
        return Outcome(native=Program(
            row["cycles"], {e: row["slots"].get(e, 0) for e in ENGINES},
            "whole memory vs reference_kernel2, local and frozen layouts, seeds 1/7/123/9241",
            note=f"form {row['form']}; readout-only bounds in the doc cover the readout region, not the kernel"))
    return run


for (_h, _b) in ((4, 8), (6, 16)):
    for _profile in ("standard", "half"):
        for _overlap in (False, True):
            _form = "half-select" if _overlap else "packed"
            register(Rung(
                name=f"packet-machine/h{_h}-b{_b}-{_profile}-{_form}", family="cold-kernel",
                interface=f"cold kernel h{_h}/b{_b}/r{_h + 1}, full memory image (values and indices)",
                machine="full 12/6/2/2/1" if _profile == "standard" else "half 6/3/1/1/1",
                contract="whole final memory equals reference_kernel2",
                native_how="scripts/research/reduced_packet_machine.py (hand emitter)",
                reference_how="none", reference_kind="none", run=_packet_machine(_h, _b, _profile, _overlap),
                needs="reference: public-style emitter at this shape",
                doc="docs/studies/reduced-packet-machines.md"))


def call_isolated(target: str, *args):
    """Call ``module:function(*args)`` in a fresh interpreter and return its JSON result.

    For a rung whose two sides need libraries that must not share a process (the native
    extension and Python OR-Tools)."""
    module, function = target.split(":")
    code = ("import json, sys, importlib; f = getattr(importlib.import_module(sys.argv[1]), sys.argv[2]); "
            "print(json.dumps(f(*json.loads(sys.argv[3]))))")
    proc = subprocess.run([sys.executable, "-c", code, module, function, json.dumps(args)], cwd=ROOT,
                          capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f"{target} failed: {proc.stderr.strip().splitlines()[-1:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _public_bank(height: int, batch: int, banked: bool):
    def run(ctx: Context) -> Outcome:
        from scripts.research.reduced_public_bank import build, count_work
        from solver.count_bounds.replay import simulate_samples

        seeds = (123, 9241, 2392, 1)
        checked = "values, indices and frame vs reference, both layouts, seeds 123/9241/2392/1"
        native = call_isolated("scripts.research.reduced_public_bank:native_control", height, batch)
        native_sim = simulate_samples(native, seeds=seeds)
        matched, _, _ = build(height, batch, banked=banked)
        matched_sim = simulate_samples(matched, seeds=seeds)
        return Outcome(
            native=Program(native_sim["cycles"], {e: count_work(native)[e] for e in ENGINES}, checked,
                           note="native greedy, per-yield-wrapped contract"),
            reference=Program(matched_sim["cycles"], {e: count_work(matched)[e] for e in ENGINES}, checked,
                              note="861 child-slice semantics re-implemented, deliberately serial"))
    return run


for (_h, _b) in ((6, 8), (7, 16)):
    for _banked in (False, True):
        register(Rung(
            name=f"public-bank/h{_h}-b{_b}/{'bank' if _banked else 'scratch'}", family="cold-kernel",
            interface=f"cold kernel h{_h}/b{_b}/r{_h + 1}: values, indices and frame",
            machine="full 12/6/2/2/1", contract="full output (values + indices), frame preserved",
            native_how="kernel_build_args.build_kernel_with_args greedy (per-yield-wrapped)",
            reference_how=("reduced_public_bank.build: 861 child-slice semantics re-implemented, deliberately "
                           "serial (not the 861 tape)"),
            reference_kind="serial-control", run=_public_bank(_h, _b, _banked), cost="medium",
            doc="docs/research/reduced-public-bank.md"))


# ============================================================================
# Public batch slices: a public reference at a reduced batch (h10/r16)
# ============================================================================

def capacity_floor(issues: dict[str, int]) -> int:
    return max(-(-issues[e] // FULL_CAPS[e]) for e in ENGINES)


NATIVE_895 = ROOT / "artifacts" / "native" / "895.kernel.json"
NATIVE_895_SHA = "fcf048e95be1388dd480b20cf782ee005daf2994a584b3fb8c7c51243e74fc45"


def native_895_tape() -> dict:
    if not NATIVE_895.exists():
        raise MissingInput(
            f"{NATIVE_895} absent: build the graded 895 with `uv run python -m scripts.research.graded_root_prefixes "
            "--rounds 16 --out <dir>` (a 16-round build) and copy <dir>/r16-incumbent.kernel.json there")
    return json.loads(NATIVE_895.read_text())


def tape_sha(tape: dict) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(tape["instrs"], separators=(",", ":")).encode()).hexdigest()


def cached_slice(tape: dict, groups: int, out: Path) -> dict:
    """public_batch_slice.measure, cached by tape digest and group count."""
    from scripts.research.public_batch_slice import measure

    path = out / "slices" / f"{tape_sha(tape)[:16]}.g{groups}.json"
    if path.exists():
        return json.loads(path.read_text())
    row = measure(tape, groups)
    row.pop("rescheduled_bundles")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row) + "\n")
    return row


def _slice_program(row: dict, what: str, batch: int) -> Program:
    """The slice's best checked program: greedy over value edges with fresh scratch addresses
    when that allocates and runs, else greedy at the inherited addresses (both in the note)."""
    checked = (f"values of items 0..{batch - 1} vs frozen reference on the full b256 image, "
               f"{row['check_seeds'][2]} inputs; slice closure sampled ({row['traced_inputs']} traced inputs, "
               "stable for 16)")
    inherited = row["rescheduled"]
    fresh = row.get("reallocated") or {}
    best = fresh if "cycles" in fresh and fresh["cycles"] <= inherited["cycles"] else inherited
    note = (f"{what} slice ({row['kept_slots']} slots), greedy-rescheduled: {inherited['cycles']} at inherited "
            "scratch addresses, " + (f"{fresh['cycles']} with fresh addresses ({fresh['words_used']} words)"
                                     if "cycles" in fresh else f"re-allocation failed ({fresh.get('error', 'not run')})")
            + f"; original-order thinned program {row['thinned']['cycles']} cycles")
    return Program(best["cycles"], best["issues"], checked, note=note)


def _slice_bounds(row: dict, side: str) -> list[Bound]:
    return [Bound(capacity_floor(row["rescheduled"]["issues"]), f"{side} slice op multiset", "capacity floor"),
            Bound(row["graph_critical_path"], f"{side} slice graph (kept addresses, Z3 memory edges)",
                  "longest latency path")] + (
        [Bound(row["value_critical_path"], f"{side} slice ops under any re-allocation (value and memory edges)",
               "longest latency path")] if "value_critical_path" in row else [])


def native_stage1_row(batch: int, out: str, budget: int = 4) -> dict:
    """Stage 1 `refine` at h10/r16 and this batch (graded, values only); cached per batch and budget."""
    from solver.count_bounds.replay import simulate_samples

    root = Path(out) / "stage1" / f"b{batch}-budget{budget}"
    kernel_path = root / "kernel.json"
    if not kernel_path.exists():
        root.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, "-m", "scripts.emission_structure", "refine", "--batch-size", str(batch),
               "--budget", str(budget), "--execution-contract", "graded", "--out", str(root / "plan.json"),
               "--save-kernel", str(kernel_path), "--trace", str(root / "trace.json")]
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        (root / "log.txt").write_text(proc.stdout + proc.stderr)
        if proc.returncode or not kernel_path.exists():
            raise RuntimeError(f"stage 1 refine failed at b{batch}: {(proc.stderr or proc.stdout).strip()[-300:]}")
    kernel = json.loads(kernel_path.read_text())
    sim = simulate_samples(kernel, seeds=(123, 9241))
    return {"cycles": sim["cycles"], "slots": issue_counts(kernel["instrs"]), "budget": budget}


def _batch_slice(public: int, batch: int, native_kind: str):
    groups = batch // 8

    def run(ctx: Context) -> Outcome:
        ref_row = cached_slice(json.loads(public_tape(public).read_text()), groups, ctx.out)
        reference = _slice_program(ref_row, f"{public} tape", batch)
        bounds = _slice_bounds(ref_row, "reference")
        if native_kind == "895":
            tape = native_895_tape()
            nat_row = cached_slice(tape, groups, ctx.out)
            native = _slice_program(nat_row, f"native 895 tape (sha256 {tape_sha(tape)[:12]}"
                                    + ("" if tape_sha(tape) == NATIVE_895_SHA else ", NOT the pinned 895") + ")",
                                    batch)
            bounds += _slice_bounds(nat_row, "native")
        elif native_kind == "stage1":
            row = call_isolated("scripts.reduced_ladder:native_stage1_row", batch, str(ctx.out))
            native = Program(row["cycles"], row["slots"],
                             "PROVED (dataflow replay) + validated in refine; values on both layouts, seeds 123/9241",
                             note=f"Stage 1 refine --batch-size {batch} --budget {row['budget']} (graded), the "
                                  "compiler's own plan search at this shape")
            bounds.append(Bound(capacity_floor(row["slots"]), "native op multiset", "capacity floor"))
        else:
            row = call_isolated("scripts.reduced_ladder:native_cold_row", 10, batch, 16, "packet",
                                str(ctx.out / "reduced-full"))
            native = Program(row["cycles"], row["slots"], "PROVED + PASSED (values only), both layouts, seeds 123/9241",
                             note="generic native flags (reduced_full_kernels packet mode), greedy")
            bounds.append(Bound(capacity_floor(row["slots"]), "native op multiset", "capacity floor"))
        return Outcome(native=native, reference=reference, bounds=bounds)
    return run


def native_cold_row(height: int, batch: int, rounds: int, mode: str, out: str) -> dict:
    """Build one native cold kernel (reduced_full_kernels.run) and return its row."""
    from scripts.research.reduced_full_kernels import run as build

    Path(out).mkdir(parents=True, exist_ok=True)
    row = build(Path(out), height, batch, rounds, mode)
    if row["status"] != "ok":
        raise RuntimeError(f"native refused: {row.get('last_error')}")
    return {"cycles": row["cycles"], "slots": {e: row["slots"][e] for e in ENGINES}}


for _native in ("895", "generic", "stage1"):
    for _public in (880, 864, 865):
        for _batch in (8, 32, 64, 128):
            if _native == "generic" and _batch == 8:
                continue  # the generic packet mode needs 32 index words
            if _native == "stage1" and _batch != 32:
                continue  # Stage 1 at reduced batch: b32 first
            register(Rung(
                name=f"slice/h10-b{_batch}-r16/{_native}-vs-{_public}", family="batch-slice",
                interface=(f"cold h10/r16 kernel on {_batch} items: tree + values[0:{_batch}] (zero indices) -> "
                           f"final values[0:{_batch}]"),
                machine="full 12/6/2/2/1",
                contract=("values only. " + (
                    "Both sides: slices of full b256 tapes on their fixed frozen addresses (items >= {b} ignored). "
                    "Fairness: a slice keeps setup amortised over 32 groups and a schedule and scratch allocation "
                    "shaped for full width" if _native == "895" else
                    "Native: its own batch-{b} graded layout. Reference: the public tape's fixed b256 frozen "
                    "addresses (items >= {b} ignored), greedy-rescheduled at its inherited scratch addresses")
                ).format(b=_batch),
                native_how={"895": "(1) like for like: the graded 895 tape (artifacts/native/895.kernel.json), "
                                   "sliced and greedy-rescheduled exactly as the reference",
                            "generic": f"(2) generic flags: generate_ssa_kernel.py greedy, reduced_full_kernels "
                                       f"packet mode at h10/b{_batch}/r16",
                            "stage1": f"(3) compiler's best: Stage 1 `emission_structure refine --batch-size "
                                      f"{_batch} --budget 4` (graded)"}[_native],
                reference_how=(f"scripts/research/public_batch_slice.py: word-level slice of the {_public} tape for "
                               f"groups 0..{_batch // 8 - 1}, greedy-rescheduled over kernel_lift's graph"),
                reference_kind="public-tape", run=_batch_slice(_public, _batch, _native), cost="medium",
                doc="docs/research/reduced-ladder.md"))


# ============================================================================
# Placeholders: interfaces with no runnable side yet (fill them, keep the names)
# ============================================================================

PLACEHOLDERS = (
    ("startup/first-bundles", "fragment",
     "cold entry: frozen header + raw memory -> the constants, broadcasts and pointers round 0 needs",
     "first 6 cycles idle: 24.375 eq (895) vs 7.875 eq (880), R/frontier-capacity.md",
     "a FragmentMemory spec of the round-0 live-ins, the 880 first bundles retimed as reference (W2)"),
    ("drain/final-stores", "fragment",
     "last hash output of each group in scratch -> 32 value VSTOREs",
     "last 6 cycles idle: 18 eq (895) vs 14.5 eq (880)",
     "a tail cut of the 880 and 895 tapes with the same live-ins (W2)"),
    ("shallow/d0-d2", "fragment",
     "cached D0-D2 selects for one group: state, path bits, cached nodes -> mixed state",
     "no isolated measurement", "880 R0-R2 group-0 cut via reduced_exact + a native lowering (W4)"),
    ("deep/d5-d9-readout", "fragment",
     "D5-D9 record readout for one group (4-word stride records, d5 anchor carry, d8 from d7 packet)",
     "portable cone 5,314 lanes vs 861 3,130 (R/d5-d9-slot-budget.md)",
     "compacted 861/864/865 group cut (reducer + retime) and a native record lowering (W5)"),
    ("d10/scalar-payload", "fragment",
     "D9 state + index -> D10 node payload landed for the hash",
     "endpoint replay 0 marginal issues (R/d5-d9-boundary.md)", "864/865 D10 cut and native terminal form (W6)"),
    ("hash/boundary-c5-tail", "fragment",
     "hash input -> stored/forwarded hash output across a round boundary (C5 tail)",
     "+256 XOR lanes vs 861/864 (R/public-hash-traces.md)",
     "864 sole-reader raw-hash fold cut vs native hash tail (W3)"),
)

for _name, _family, _iface, _why, _needs in PLACEHOLDERS:
    register(Rung(
        name=_name, family=_family, interface=_iface, machine="full 12/6/2/2/1",
        contract="FragmentMemory (to be fixed by whoever fills the rung)",
        native_how="MISSING", reference_how="MISSING", reference_kind="none", run=None,
        needs=f"{_needs}. Motivation: {_why}"))


# ============================================================================
# Round-prefix slices: dozens of cycles (scripts/research/prefix_slice.py)
# ============================================================================

def cached_prefix(tape: dict, groups: int, rounds: int, out: Path) -> dict:
    from scripts.research.prefix_slice import measure

    path = out / "prefixes" / f"{tape_sha(tape)[:16]}.g{groups}.r{rounds}.json"
    if path.exists():
        return json.loads(path.read_text())
    row = measure(tape, groups, rounds)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row) + "\n")
    return row


def _prefix_program(row: dict, what: str) -> Program:
    candidates = [(name, row[name]) for name in ("reallocated", "rescheduled", "thinned") if "cycles" in row[name]]
    name, best = min(candidates, key=lambda item: item[1]["cycles"])
    detail = ", ".join(f"{n} {row[n].get('cycles', 'failed')}" for n in ("thinned", "rescheduled", "reallocated"))
    return Program(best["cycles"], best["issues"],
                   f"live-out scratch words vs reference hash inputs, {row['check_seeds'][2]} inputs; slice closure "
                   f"sampled ({row['traced_inputs']} inputs)",
                   note=f"{what} prefix slice ({row['kept_slots']} slots), best = {name}; {detail}")


def _prefix_bounds(row: dict, side: str) -> list[Bound]:
    return [Bound(row["value_critical_path"], f"{side} slice ops under any re-allocation", "longest latency path")]


def _prefix(public: int, groups: int, rounds: int):
    def run(ctx: Context) -> Outcome:
        ref = cached_prefix(json.loads(public_tape(public).read_text()), groups, rounds, ctx.out)
        nat = cached_prefix(native_895_tape(), groups, rounds, ctx.out)
        return Outcome(native=_prefix_program(nat, "native 895 tape"), reference=_prefix_program(ref, f"{public} tape"),
                       bounds=_prefix_bounds(ref, "reference") + _prefix_bounds(nat, "native"))
    return run


for _public in (880, 864, 865):
    for _groups in (1, 4):
        for _rounds in (1, 3, 5):
            register(Rung(
                name=f"prefix/g{_groups}-r{_rounds}/895-vs-{_public}", family="round-prefix",
                interface=(f"cold h10 start, {_groups * 8} items, rounds 0..{_rounds - 1}: tree + values[0:{_groups * 8}] "
                           f"(zero indices) -> hash input of round {_rounds} per item (in scratch)"),
                machine="full 12/6/2/2/1",
                contract=("both sides are slices of full b256 tapes on their fixed frozen addresses; live-outs in "
                          "scratch; values only. Fairness: setup amortised over 32 groups and a schedule shaped for "
                          "full width are inherited, then rescheduled (greedy, inherited and fresh addresses)"),
                native_how="(1) like for like: the graded 895 tape, prefix-sliced and rescheduled exactly as the reference",
                reference_how=f"scripts/research/prefix_slice.py on the {_public} tape",
                reference_kind="public-tape", run=_prefix(_public, _groups, _rounds), cost="medium",
                fix="", doc="docs/research/reduced-ladder.md"))


# ============================================================================
# Rungs owned by other streams (run in their PRs until they register here)
# ============================================================================

EXTERNAL = (
    # name, owner, where, known fix, state
    ("startup/4", "W2", "PR #241 / #252 (scripts/research/endpoint_rungs.py)", "R30 header read, R35 pointer "
     "increments", "not started"),
    ("startup/8", "W2", "PR #241 / #252", "R30 header read, R35 pointer increments", "not started"),
    ("drain/8", "W3", "PR #254 + tail reallocation", "R28 hash-tail fold, tail scratch reallocation", "not started"),
    ("setup/cached-pairs", "NW-B", "PR #257", "cached-pair setup fix", "compiler emits it"),
    ("setup/all-broadcasts", "NW-B", "PR #251", "R32 vector constants from a ones vector", "not started"),
    ("setup/addr-arms", "NW-B", "PR #251", "", "not started"),
    ("nwa-loaded/*", "W8", "PR #245", "R29 bilinear address, R31 signed offset, R33", "not started"),
    ("hash-tail/fragment", "W3", "PR #253", "R28 hash-tail fold", "not started"),
)

for _name, _owner, _where, _fix, _state in EXTERNAL:
    register(Rung(
        name=_name, family="external", interface=f"see {_where}", machine="full 12/6/2/2/1",
        contract="see the owner's PR", native_how="owner's PR", reference_how="owner's PR",
        reference_kind="none", run=None, owner=_owner, fix=_fix, fix_state=_state,
        reported=f"run in {_where}; verdict not imported", needs=f"register the runnable rung here ({_where})"))


def annotate(prefix: str, **fields) -> None:
    for name, rung in RUNGS.items():
        if name.startswith(prefix):
            for key, value in fields.items():
                setattr(rung, key, value)


annotate("warm-packet/", native_kind="hand-written", fix_state="hand-written match",
         fix="emit the packet lowering from the compiler (spec-packet inference is the route)")
SPEC_FIX = "move spec packet inference (spec_packet_choice) into the compiler's emission choices"
annotate("spec-packet/", native_kind="spec-inferred", fix_state="hand-written match", fix=SPEC_FIX)
annotate("880-group-packet/", native_kind="spec-inferred", fix_state="hand-written match", fix=SPEC_FIX)
annotate("bank-handoff/", native_kind="hand-written")
annotate("kiet865-", owner="W5", native_kind="none", fix="4-word record D5/D6 lowering")
annotate("861-", owner="W5", native_kind="none", fix="native lowering on the exported 861 boundary")
annotate("packet-machine/", native_kind="hand-written")
annotate("startup/first-bundles", owner="W2")
annotate("drain/final-stores", owner="W2")
annotate("shallow/d0-d2", owner="W4")
annotate("deep/d5-d9-readout", owner="W5")
annotate("d10/scalar-payload", owner="W6")
annotate("hash/boundary-c5-tail", owner="W3")
for _name, _rung in RUNGS.items():
    if "/stage1-vs-" in _name:
        _rung.fix = ("reference not yet at its best: re-allocate the slice's scratch (value-edge longest path is "
                     "far below its inherited-address path) before trusting a BEAT")
    elif "/generic-vs-" in _name:
        _rung.fix = "Stage 1 refine at the reduced batch (the generic flags are not the compiler's best plan)"
    elif _name.startswith("prefix/") and "-r1/" in _name:
        _rung.fix = ("round-0 start-up: the 895's first round is 2-3 cycles longer than the public kernels' "
                     "(see W2's startup rungs: header read R30, pointer increments R35)")
        _rung.owner = "W2"
    elif "/895-vs-" in _name:
        _rung.fix = ("unclassified: both sides are greedy-rescheduled slices of b256 tapes (latency-bound); "
                     "compare the two slices' op graphs before assigning a lever")
    if _rung.run is None and _rung.family != "external":
        _rung.native_kind = "none"


# ============================================================================
# Driver
# ============================================================================

def run_child(name: str, ctx: Context) -> dict:
    rung = RUNGS[name]
    started = time.monotonic()
    try:
        outcome = rung.run(ctx)
        status = "ok"
        error = ""
    except MissingInput as exc:
        outcome, status, error = Outcome(), "missing-input", str(exc)
    except Exception as exc:  # noqa: BLE001 - recorded, never presented as a result
        outcome, status, error = Outcome(), "error", f"{type(exc).__name__}: {exc}"
    return {"rung": name, "status": status, "error": error, "seconds": round(time.monotonic() - started, 1),
            "verdict": verdict(outcome, rung) if status == "ok" else status.upper(),
            "outcome": asdict(outcome), "cases": ctx.cases}


def run_isolated(name: str, ctx: Context) -> dict:
    result_path = ctx.out / "rungs" / (name.replace("/", "__") + ".json")
    result_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "scripts.reduced_ladder", "--child", name, "--out", str(ctx.out),
           "--cases", str(ctx.cases), "--child-result", str(result_path)]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if proc.returncode or not result_path.exists():
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
        return {"rung": name, "status": "error", "verdict": "ERROR", "outcome": asdict(Outcome()),
                "error": f"child exit {proc.returncode}: {' | '.join(tail)}", "cases": ctx.cases}
    return json.loads(result_path.read_text())


def load_results(out: Path) -> dict:
    path = out / "results.json"
    return json.loads(path.read_text()) if path.exists() else {"rungs": {}}


def git_revision() -> str:
    proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                           capture_output=True, text=True).stdout.strip()
    return proc.stdout.strip() + ("+dirty" if dirty else "")


def _fmt_issues(program: dict | None) -> str:
    if not program:
        return "—"
    return "/".join(str(program["issues"].get(e, 0)) for e in ENGINES)


def _fmt_cycles(program: dict | None) -> str:
    if not program or program.get("cycles") is None:
        return "—"
    if program.get("cycles_kind") != "executed":
        return f"({program['cycles']} span)"
    return str(program["cycles"])


def native_minus_bound(native: dict | None, bounds: list[dict]) -> str:
    """Native cycles minus the strongest bound that covers the native side (its own lowering
    family or op graph, or the interface). Never a bound on the reference's graph."""
    if not native or native.get("cycles") is None or native.get("cycles_kind") != "executed":
        return "—"
    own = [b["cycles"] for b in bounds if b["applies_to"].startswith(("native", "interface"))]
    return str(native["cycles"] - max(own)) if own else "—"


def rung_status(name: str, results: dict) -> str:
    rung = RUNGS[name]
    if rung.run is None:
        return placeholder_outcome(rung)
    entry = results["rungs"].get(name)
    return entry["verdict"] if entry else "NOT RUN"


def deficiencies(results: dict) -> list[tuple]:
    """Open defects, most severe first: LOSE (by size), NO-NATIVE, other unresolved, then
    hand-written matches (the compiler does not emit them yet)."""
    rows = []
    for name, rung in RUNGS.items():
        status = rung_status(name, results)
        if status.startswith("LOSE by "):
            rows.append((0, -int(status.split()[-1]), name, rung, status))
        elif status == "NO-NATIVE":
            rows.append((1, 0, name, rung, status))
        elif rung.family == "external":
            rows.append((2, 0, name, rung, rung.reported))
        elif status.split()[0] in PASSING and rung.native_kind != "compiler":
            rows.append((3, 0, name, rung, f"{status} ({rung.native_kind} native)"))
        elif status.split()[0] not in PASSING and status not in ("NO-REFERENCE", "NOT RUN"):  # errors
            rows.append((2, 0, name, rung, status))
    return sorted(rows, key=lambda r: (r[0], r[1], r[2]))


def deficiency_table(results: dict) -> str:
    lines = ["| Rung | Owner | Status | Known fix | Fix state |", "|---|---|---|---|---|"]
    for _, _, name, rung, status in deficiencies(results):
        lines.append(f"| `{name}` | {rung.owner} | {status} | {rung.fix or '—'} | {rung.fix_state} |")
    return "\n".join(lines)


def markdown_table(results: dict, names=None) -> str:
    rows = ["| Rung | Owner | Machine | Native cycles | Reference cycles | Verdict | Native − bound | Bounds | "
            "Native ALU/VALU/LOAD/STORE/FLOW | Reference ALU/VALU/LOAD/STORE/FLOW | Ref kind |",
            "|---|---|---|---:|---:|---|---:|---|---|---|---|"]
    for name in names or [n for n, r in RUNGS.items() if r.family != "external"]:
        rung = RUNGS[name]
        entry = results["rungs"].get(name)
        if rung.run is None:
            verdict_text, native, reference, bounds = placeholder_outcome(rung) + " (placeholder)", None, None, []
        elif entry is None:
            verdict_text, native, reference, bounds = "not run", None, None, []
        else:
            outcome = entry["outcome"]
            native, reference, bounds = outcome["native"], outcome["reference"], outcome["bounds"]
            verdict_text = entry["verdict"]
            if entry["status"] != "ok":
                verdict_text += f": {entry['error'][:80]}"
        bound_text = "; ".join(f"≥{b['cycles']} ({b['applies_to']})" for b in bounds) or "—"
        gap = native_minus_bound(native, bounds)
        rows.append(f"| `{name}` | {rung.owner} | {rung.machine.split()[0]} | {_fmt_cycles(native)} | "
                    f"{_fmt_cycles(reference)} | {verdict_text} | {gap} | {bound_text} | {_fmt_issues(native)} | "
                    f"{_fmt_issues(reference)} | {rung.reference_kind} |")
    return "\n".join(rows)


FAMILY_NOTES = {
    "batch-slice": (
        "The public builders assert h10/b256/r16, so no public kernel can be captured at a reduced shape. "
        "These rungs keep the full-size emissions and reduce the batch: `scripts/research/public_batch_slice.py` "
        "executes a tape, records for every written word the words it was computed from (lane-exact; scalar "
        "operands and addresses feed every lane, memory by concrete address), and keeps every slot that owns a "
        "word in the backward closure of the final values of items 0..8G-1, unioned over random inputs until 16 "
        "in a row add nothing. **What the sampling guarantees:** every kept slot is needed on some traced input, "
        "and the slice is checked on 128 fresh inputs, so a missing slot shows up only if its dependence fires "
        "on none of ~150 inputs; nothing proves completeness for every input (a rare data-dependent store->load "
        "alias could be missed, which would make the slice wrong, not slower). A sound over-approximation "
        "exists: the backward closure over exact per-word scratch effects (static, input-independent) plus "
        "kernel_lift's Z3 may-alias memory edges (Assumption A). It needs a lift of the full b256 tape (over 11 "
        "CPU minutes for the 880, not finished) and has not been run, so the size of the sampled slice relative "
        "to the sound one is not measured. Vector ops shared with other groups stay whole; their other lanes compute "
        "garbage that nothing reads. The kept slots are rescheduled two ways and the faster checked program is "
        "the side's cycles: `reschedule_kernel.greedy` over `kernel_lift.lift`'s graph of the kept program (exact "
        "scratch edges at the inherited addresses, memory edges where Z3 finds addresses can be equal, "
        "Assumption A), and `slice_realloc.reallocate`: greedy over value and memory edges only, then fresh "
        "scratch addresses (blocks keep vector contiguity). Each is checked on 128 fresh inputs. First runs take "
        "up to ~8 min per 864/865 b128 slice (Z3); slices are cached under artifacts/reduced-ladder/slices/. The slice closure is sampled, not proved. `895-vs-*` rungs slice the graded 895 "
        "tape with the same slicer and rescheduler (like for like: both are b256 emissions on fixed frozen "
        "addresses); `generic-vs-*` rungs compile natively at the reduced batch with generic flags (not the "
        "895 configuration). **Regime caveat:** at b8-b128 the slices sit near the longest path of their own "
        "graph and far above their capacity floor, i.e. they are latency-bound, while the b256 kernels are "
        "throughput-bound. A batch-slice verdict therefore compares per-group dependence depth plus setup, not "
        "the work-lane gap that separates 895 from 880 at full size."),
    "round-prefix": (
        "Dozens-of-cycles rungs: groups 0..G-1 and rounds 0..k of a full b256 tape, with the hash input of round "
        "k+1 per item (state XOR next node) as the live-out in scratch. Tapes that defer the hash's final XOR "
        "into their node tables hold that value exactly, so it is located by value (the first written word that "
        "equals it on every traced input). The slice is the word-level closure of those live-outs, unioned over "
        "inputs until stable (sampled), then the best of: original-order thinned, greedy at inherited addresses, "
        "greedy over value edges with fresh addresses (live-outs kept to the end). Both sides are full-width "
        "emissions sliced the same way; the native side is the graded 895 tape. Bounds are value-edge longest "
        "paths of each side's own slice ops."),
    "public-fragment": (
        "Retained slices of public tapes replayed in their original bundles. Their spans are not compacted "
        "programs and are never compared."),
}


def rung_catalogue() -> str:
    lines = []
    for family in dict.fromkeys(r.family for r in RUNGS.values()):
        lines.append(f"### {family}\n")
        if family in FAMILY_NOTES:
            lines.append(FAMILY_NOTES[family] + "\n")
        for rung in (r for r in RUNGS.values() if r.family == family):
            lines.append(f"- **`{rung.name}`** ({rung.cost}). Interface: {rung.interface}. Contract: "
                         f"{rung.contract}. Native: {rung.native_how}. Reference: {rung.reference_how}."
                         + (f" Needs: {rung.needs}." if rung.needs else "")
                         + (f" Doc: `{rung.doc}`." if rung.doc else ""))
        lines.append("")
    return "\n".join(lines)


DOC_HEAD = """# Reduced reference ladder

Generated by `uv run python -m scripts.reduced_ladder --write-doc docs/research/reduced-ladder.md` from
`artifacts/reduced-ladder/results.json`; edit the harness (`scripts/reduced_ladder.py`), not this table.
Skill: `.cursor/skills/use-reduced-ladder/SKILL.md`.

Each row is one rung: a fixed interface, machine and contract on which a native program and a reference program
are both executed and checked. **Cycles are executed lengths on the sampled inputs, never bounds.** A bound is
listed only with what it covers (a bound on the reference's fixed graph is not a bound on the interface).
"(N span)" marks a reference that is a retained slice of a public tape replayed in its original bundles, not
a compacted program: it cannot be compared, so such rows stay NO-NATIVE / NO-REFERENCE whatever the span.
Issue counts are ALU/VALU/LOAD/STORE/FLOW slots issued. Reference kinds: `public-tape` (ops taken from a public
kernel), `public-motif` (a public mechanism re-emitted at this shape), `semantic-spec` (reference semantics
only), `serial-control` (a deliberately serial re-implementation: a verdict against it is not a native-vs-public
measurement), `none`.
"""


def write_doc(path: Path, results: dict) -> None:
    meta = results.get("meta", {})
    revisions = sorted({entry.get("revision", "?") for entry in results["rungs"].values()})
    text = (DOC_HEAD + f"\nMeasured at {', '.join(f'`{r}`' for r in revisions)} with {meta.get('cases', '?')} "
            "sampled cases per fragment rung (where the rung samples).\n\n## Open deficiencies\n\n"
            "Every LOSE and NO-NATIVE rung is a compiler defect to close (WORKER_RULES, 2026-12-01), most severe "
            "first; hand-written matches stay open until the compiler emits the form at that shape. NO-REFERENCE "
            "rungs are not defects of the compiler and are listed only in the results.\n\n" + deficiency_table(results)
            + "\n\n## Results\n\n" + markdown_table(results)
            + "\n\n## Rungs\n\n" + rung_catalogue())
    path.write_text(text.rstrip() + "\n")


def select(args) -> list[str]:
    names = list(RUNGS)
    if args.rung:
        unknown = [n for n in args.rung if n not in RUNGS]
        if unknown:
            raise SystemExit(f"unknown rung(s): {unknown}; see --list")
        return args.rung
    if args.family:
        names = [n for n in names if RUNGS[n].family in args.family]
    if args.prefix:
        names = [n for n in names if any(n.startswith(p) for p in args.prefix)]
    allowed = {"light", "medium"} | ({"heavy"} if args.include_heavy else set())
    return [n for n in names if RUNGS[n].run is not None and RUNGS[n].cost in allowed]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rung", action="append", help="run this rung (repeatable); default: all runnable")
    parser.add_argument("--prefix", action="append", help="run rungs whose name starts with this (repeatable)")
    parser.add_argument("--family", action="append", help="run rungs of this family (repeatable)")
    parser.add_argument("--include-heavy", action="store_true", help="also run heavy rungs (coordinator OK first)")
    parser.add_argument("--cases", type=int, default=256, help="sampled cases for fragment rungs (default 256)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--list", action="store_true", help="list rungs and exit")
    parser.add_argument("--markdown", action="store_true", help="print the table from saved results; run nothing")
    parser.add_argument("--write-doc", type=Path, help="write the results doc from saved results; run nothing")
    parser.add_argument("--gate", action="store_true",
                        help="exit 1 unless every selected rung (--rung/--prefix/--family) is MATCH or BEAT in "
                             "the saved results; with --fresh, run the runnable ones first")
    parser.add_argument("--fresh", action="store_true", help="with --gate: run the selected rungs before gating")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    parser.add_argument("--child-result", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.cases < 1:
        parser.error("--cases must be positive")
    out = args.out.resolve()

    if args.child:
        result = run_child(args.child, Context(out=out, cases=args.cases))
        args.child_result.write_text(json.dumps(result, indent=2) + "\n")
        return 0
    if args.list:
        for name, rung in RUNGS.items():
            state = "placeholder" if rung.run is None else rung.cost
            print(f"{name:48} {rung.family:16} {state:11} ref={rung.reference_kind}")
        return 0
    results = load_results(out)
    if args.gate:
        if not (args.rung or args.prefix or args.family):
            parser.error("--gate needs the rungs it gates on (--rung, --prefix or --family)")
        gated = gate_select(args)
        if args.fresh:
            runnable = [n for n in gated if RUNGS[n].run is not None]
            run_rungs(runnable, out, args.cases, results)
        return gate(gated, results)
    if args.markdown or args.write_doc:
        if args.write_doc:
            write_doc(args.write_doc, results)
        else:
            print(markdown_table(results))
        return 0

    names = select(args)
    run_rungs(names, out, args.cases, results)
    print()
    print(markdown_table(results, names))
    return 0


def gate_select(args) -> list[str]:
    if args.rung:
        unknown = [n for n in args.rung if n not in RUNGS]
        if unknown:
            raise SystemExit(f"unknown rung(s): {unknown}; see --list")
        return list(args.rung)
    names = list(RUNGS)
    if args.family:
        names = [n for n in names if RUNGS[n].family in args.family]
    if args.prefix:
        names = [n for n in names if any(n.startswith(p) for p in args.prefix)]
    if not names:
        raise SystemExit("--gate selected no rung")
    return names


def gate(names: list[str], results: dict) -> int:
    failed = 0
    for name in names:
        status = rung_status(name, results)
        ok = status.split()[0] in PASSING
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name:48} {status}  owner={RUNGS[name].owner}")
    print(f"gate: {len(names) - failed}/{len(names)} rungs MATCH or BEAT")
    return 1 if failed else 0


def run_rungs(names: list[str], out: Path, cases: int, results: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    ctx = Context(out=out, cases=cases)
    revision = git_revision()
    for name in names:
        entry = run_isolated(name, ctx)
        entry["revision"] = revision
        results["rungs"][name] = entry
        results["meta"] = {"cases": cases}
        (out / "results.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
        native, reference = entry["outcome"]["native"], entry["outcome"]["reference"]
        print(f"{name:48} {entry['verdict']:14} native={_fmt_cycles(native):>8} "
              f"reference={_fmt_cycles(reference):>10} ({entry.get('seconds', '?')}s)"
              + (f"  {entry['error']}" if entry.get("error") else ""), flush=True)


if __name__ == "__main__":
    sys.exit(main())
