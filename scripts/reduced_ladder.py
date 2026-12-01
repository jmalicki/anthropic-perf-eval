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
        return Outcome(
            reference=Program(solved["upper_bound"], issue_counts(program),
                              f"donor-vs-retimed scratch and memory equality + 880-full-packet oracle, {seeds} seeds",
                              note="880 group-0 ops (8 packet loads, 8 root XORs, 2 vselects), retimed"),
            bounds=[Bound(solved["lower_bound"], "reference fixed DAG", f"CP-SAT {solved['status']}")],
        )
    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(Rung(
        name=f"880-group-packet/{_profile}", family="warm-fragment",
        interface="8 pointers, 8 states, 8 Booleans -> X=S^mem[P+2] (8 lanes), C=mem[P+B] (8 lanes); memory read-only",
        machine=_caps, contract="memory immutable; observables at the donor's scratch words",
        native_how="MISSING: no native synthesis of the full 8-lane group (W4)",
        reference_how="scripts/research/reduced_exact.py on reduced_880_group.json", reference_kind="public-tape",
        run=_group_packet(_profile), needs="native: extend blind_reduced_kernel.warm_packet to 8 lanes (W4)",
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
# NW-A: one group's child-select consumer (docs/research/child-select-consumer.md)
# ============================================================================

GRADED_895 = ROOT / "artifacts" / "address-contracts" / "graded.kernel.json"
GRADED_895_SHA256 = "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23"
NWA_INTERFACE = ("one group, round r: live-ins P (record address), S (round r-1 state), T (round r-1 hash "
                 "output), B (branch bit) per lane -> X=S^root(P), Y=T^child(P,B) (round r hash input); "
                 "record layout and placement are the lowering's own; T released at cycle 8, B at 9")
NWA_SITES = {"r4-g0": (4, 0), "r6-g0": (6, 0), "r15-g1": (15, 1)}


def graded_895() -> Path:
    import hashlib

    if not GRADED_895.exists():
        raise MissingInput(f"{GRADED_895} absent: run `uv run python -m scripts.verify_address_execution_contracts "
                           "--out artifacts/address-contracts` (needs the native extension) or copy the graded 895 "
                           "kernel there")
    if hashlib.sha256(GRADED_895.read_bytes()).hexdigest() != GRADED_895_SHA256:
        raise MissingInput(f"{GRADED_895} is not the graded 895 kernel (sha256 {GRADED_895_SHA256[:12]}...)")
    return GRADED_895


def _nwa(site: str, native_side: str, donor: int, profile: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research import child_select_fragment as cs

        rnd, group = NWA_SITES[site]
        caps = cs.FULL if profile == "full" else cs.HALF
        cases = min(ctx.cases, 64)
        sides = []
        for which in (native_side, donor):
            if which == "today":
                frag = cs.tape_fragment(graded_895(), rnd, group)
            elif which == "rewrite":
                frag = cs.rewrite_fragment()
            else:
                frag = cs.tape_fragment(public_tape(which), rnd, group)
            solved, code = cs.measure(frag, caps, late=8)
            checked = (cs.check_rewrite(frag, solved["times"], cases) if which == "rewrite"
                       else cs.check_tape(frag, solved["times"], cases))
            sides.append((frag, solved, code, checked))
        (nf, ns, nc, nchk), (rf, rs, rc, rchk) = sides
        note = {"today": "graded 895 slice: pack-XOR (both arms XORed, one vselect)",
                "rewrite": "hand lowering of the overlap form on child-first records; no compiler emission yet"}
        return Outcome(
            native=Program(ns["upper_bound"], issue_counts(nc), nchk, note=note[native_side]),
            reference=Program(rs["upper_bound"], issue_counts(rc), rchk,
                              note=f"{donor} slice, retimed (CP-SAT optimal for its fixed placement)"),
            bounds=[Bound(ns["lower_bound"], "native program's fixed DAG and placement", f"CP-SAT {ns['status']}"),
                    Bound(rs["lower_bound"], "reference fixed DAG and placement", f"CP-SAT {rs['status']}")],
        )
    return run


for _site in NWA_SITES:
    for _native, _donor in (("today", 880), ("rewrite", 880), ("today", 864)):
        for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
            register(Rung(
                name=f"nwa/{_site}/{_native}-vs-{_donor}/{_profile}", family="nwa-child-select",
                interface=NWA_INTERFACE, machine=_caps,
                contract="memory immutable; tape slices replayed against the full run's per-op writes",
                native_how=("graded 895 tape slice (scripts/research/child_select_fragment.py)" if _native == "today"
                            else "child_select_fragment.rewrite_program (hand lowering, child-first records)"),
                reference_how=f"{_donor} tape slice, same harness", reference_kind="public-tape",
                run=_nwa(_site, _native, _donor, _profile), cost="light",
                doc="docs/research/child-select-consumer.md"))


LOADED_INTERFACE = ("steady state, blocks of 8 groups: per group h1=H(Z), h2=H(h1), R3 record address, root XOR, "
                    "h3, bit, child select + XOR, h4 [two sites: + R5 address, root XOR, h5, bit, R6 child, h6]; "
                    "cycles = executed cycles per extra block (32 vs 24 groups)")
LOADED_SITES = {"1site": 1, "2site": 2}
# flow background per group making native's FLOW share match the graded 895's (846 / 895)
LOADED_BACKGROUND = {"1site": (0, 2), "2site": (0, 3)}
LOADED_PAIRS = {"1site": (("native-today", "880-form"), ("rewrite-overlap", "880-form"), ("native-today", "864-form")),
                "2site": (("native-today", "864-form"), ("rewrite-overlap", "864-form"),
                          ("rewrite-route6", "864-form"), ("native-route6", "864-form"), ("864-route6", "864-form"))}


def _nwa_loaded(sites: int, background: int, native: str, reference: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research import child_select_loaded as cl

        sides = [cl.marginal(name, sites, background) for name in (native, reference)]
        progs = []
        for name, side in zip((native, reference), sides):
            per = side["per_block"]
            issues = {"alu": per["alu"], "valu": per["valu_fixed"] + per["shiftable"], "load": per["load"],
                      "store": per["store"], "flow": per["flow"]}
            progs.append(Program(side["marginal"], issues, side["checked"],
                                 note=f"{name}: II {side['ii']} (floor {side['ii_floor']}); issues per block with "
                                      f"every shiftable op counted as VALU; lanes {per['lanes']}"))
        return Outcome(native=progs[0], reference=progs[1], bounds=[
            Bound(sides[0]["ii_floor"], "native program's per-block demand (capacity floor, attained)", "arithmetic"),
            Bound(sides[1]["ii_floor"], "reference per-block demand (capacity floor, attained)", "arithmetic")])
    return run


for _site, _n in LOADED_SITES.items():
    for _bg in LOADED_BACKGROUND[_site]:
        for _native, _ref in LOADED_PAIRS[_site]:
            register(Rung(
                name=f"nwa-loaded/{_site}/bg{_bg}/{_native}-vs-{_ref}", family="nwa-child-select",
                interface=LOADED_INTERFACE + (f"; {_bg} extra vselects per group stand for the rest of the kernel's "
                                              "FLOW" if _bg else ""),
                machine="full 12/6/2/2/1",
                contract="values in scratch vs Python oracle; scratch enlarged (placement not binding)",
                native_how=f"scripts/research/child_select_loaded.py {_native}",
                reference_how=f"{_ref}: the public consumer and address forms re-emitted at this shape",
                reference_kind="public-motif", run=_nwa_loaded(_n, _bg, _native, _ref), cost="light",
                doc="docs/research/child-select-consumer.md"))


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


def markdown_table(results: dict, names=None) -> str:
    rows = ["| Rung | Machine | Native cycles | Reference cycles | Verdict | Bounds | "
            "Native ALU/VALU/LOAD/STORE/FLOW | Reference ALU/VALU/LOAD/STORE/FLOW | Ref kind |",
            "|---|---|---:|---:|---|---|---|---|---|"]
    for name in names or RUNGS:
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
        rows.append(f"| `{name}` | {rung.machine.split()[0]} | {_fmt_cycles(native)} | {_fmt_cycles(reference)} | "
                    f"{verdict_text} | {bound_text} | {_fmt_issues(native)} | {_fmt_issues(reference)} | "
                    f"{rung.reference_kind} |")
    return "\n".join(rows)


def rung_catalogue() -> str:
    lines = []
    for family in dict.fromkeys(r.family for r in RUNGS.values()):
        lines.append(f"### {family}\n")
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
    text = (DOC_HEAD + f"\nMeasured at `{meta.get('revision', '?')}` with {meta.get('cases', '?')} sampled cases "
            "per fragment rung (where the rung samples).\n\n## Results\n\n" + markdown_table(results)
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
    if args.markdown or args.write_doc:
        if args.write_doc:
            write_doc(args.write_doc, results)
        else:
            print(markdown_table(results))
        return 0

    names = select(args)
    out.mkdir(parents=True, exist_ok=True)
    ctx = Context(out=out, cases=args.cases)
    for name in names:
        entry = run_isolated(name, ctx)
        results["rungs"][name] = entry
        results["meta"] = {"revision": git_revision(), "cases": args.cases}
        (out / "results.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
        native, reference = entry["outcome"]["native"], entry["outcome"]["reference"]
        print(f"{name:48} {entry['verdict']:14} native={_fmt_cycles(native):>8} "
              f"reference={_fmt_cycles(reference):>10} ({entry.get('seconds', '?')}s)"
              + (f"  {entry['error']}" if entry.get("error") else ""), flush=True)
    print()
    print(markdown_table(results, names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
