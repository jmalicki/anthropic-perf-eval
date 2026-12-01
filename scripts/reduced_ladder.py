"""Reduced reference ladder: one scoreboard of native-vs-reference rungs.

    uv run python -m scripts.reduced_ladder --list
    uv run python -m scripts.reduced_ladder [--rung NAME ...] [--family F] [--include-heavy]
    uv run python -m scripts.reduced_ladder --markdown          # table from the saved results
    uv run python -m scripts.reduced_ladder --write-doc docs/research/reduced-ladder.md
    uv run python -m scripts.reduced_ladder --check-doc docs/research/reduced-ladder.md

A rung fixes one interface (a semantic function with its ports, or a reduced
whole-kernel shape), one machine (issue widths) and one contract. It names how
the native program and the reference program are produced, runs both, checks
both against the rung's reference semantics and reports cycles and issue
counts. Its verdict compares only executed, compacted programs on that same
interface:

    MATCH, BEAT by N, LOSE by N   compiler-built native vs reference cycles
    HAND-WRITTEN <cmp>            the native side is not the compiler's output
                                  (research synthesizer or hand emitter)
    CONTROL-ONLY <cmp>            the reference is a deliberately serial control,
                                  not a public kernel
    NOT PROVED (...)              a side's timing comes from a CP-SAT solve that
                                  did not return OPTIMAL (load-dependent)
    REFUSED                       the native builder refused the shape (note shown)
    NO-REFERENCE                  no reference program on this interface (yet)
    NO-NATIVE                     no native program on this interface (yet)

Only an unqualified MATCH or BEAT means the compiler matches the reference.
Every executed program is built from its bundles (Program.from_bundles), which
checks each bundle against the rung's machine widths and derives cycles and
issue counts; the harness refuses an executed program not checked that way.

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
MACHINE_CAPS = {"full": FULL_CAPS, "half": HALF_CAPS}
# Who built the native side. Only "compiler" (generate_ssa_kernel / kernel_build_args) can close a
# rung; a research synthesizer (hand-modelled forms + a Python CP-SAT solve) or a hand emitter
# shows that a program exists, not that the compiler emits it.
NATIVE_KINDS = ("compiler", "research-synth", "hand-emitter", "none")
REFERENCE_KINDS = ("public-tape", "public-motif", "semantic-spec", "serial-control", "none")
DEFAULT_OUT = ROOT / "artifacts" / "reduced-ladder"
PUBLIC = ROOT / "artifacts" / "public-kernels"


# ============================================================================
# Rung API (keep small and stable: other streams add rungs and cite rows)
# ============================================================================


@dataclass
class Program:
    """One executed side of a rung.

    Build an executed program with ``Program.from_bundles``: it checks the bundles against the
    rung's machine and derives cycles and issue counts. The harness refuses an executed program
    whose ``caps`` are not the rung's machine (see ``check_outcome``)."""

    cycles: int | None
    issues: dict[str, int]
    checked: str  # what was executed and compared, on which inputs
    cycles_kind: str = "executed"  # "executed" (a compact program) or "uncompacted-span"
    note: str = ""
    # Status of the CP-SAT solve that fixed this program's timing ("" = no solver: a
    # deterministic construction). Anything but OPTIMAL makes the verdict NOT PROVED.
    solver_status: str = ""
    caps: dict[str, int] | None = None  # issue widths every bundle was checked against

    @classmethod
    def from_bundles(
        cls,
        bundles,
        ctx: "Context",
        checked: str,
        *,
        cycles: int | None = None,
        solver_status: str = "",
        note: str = "",
    ) -> "Program":
        """An executed program from its bundles, checked against the rung's machine.

        ``cycles`` defaults to the bundle count; pass the simulator's count for a program whose
        bundles are not all issue cycles (it may not exceed the bundle count)."""
        for t, bundle in enumerate(bundles):
            for engine, slots in bundle.items():
                if engine in ENGINES and len(slots) > ctx.caps[engine]:
                    raise CapacityError(f"bundle {t}: {len(slots)} {engine} slots > {ctx.caps[engine]} ({ctx.machine})")
        if cycles is None:
            cycles = len(bundles)
        elif cycles > len(bundles):
            raise ValueError(f"{cycles} executed cycles from {len(bundles)} bundles")
        return cls(cycles, issue_counts(bundles), checked, note=note, solver_status=solver_status, caps=dict(ctx.caps))


class CapacityError(ValueError):
    """A bundle issues more slots than the rung's machine allows."""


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
    native_kind: str  # compiler | research-synth | hand-emitter | none (NATIVE_KINDS)
    run: Callable[["Context"], Outcome] | None = None
    cost: str = "light"  # light (seconds) | medium (native builds / CP-SAT < 1 min) | heavy
    needs: str = ""  # for placeholders: what would fill the missing side
    doc: str = ""

    @property
    def caps(self) -> dict[str, int]:
        return MACHINE_CAPS[self.machine.split()[0]]


@dataclass
class Context:
    out: Path
    cases: int = 256
    machine: str = "full 12/6/2/2/1"  # the rung's machine; Program.from_bundles checks against it

    @property
    def caps(self) -> dict[str, int]:
        return MACHINE_CAPS[self.machine.split()[0]]


RUNGS: dict[str, Rung] = {}


def register(rung: Rung) -> Rung:
    if rung.name in RUNGS:
        raise ValueError(f"duplicate rung {rung.name}")
    if rung.native_kind not in NATIVE_KINDS or rung.reference_kind not in REFERENCE_KINDS:
        raise ValueError(
            f"{rung.name}: unknown native_kind {rung.native_kind!r} or reference_kind {rung.reference_kind!r}"
        )
    if rung.machine.split()[0] not in MACHINE_CAPS:
        raise ValueError(f"{rung.name}: unknown machine {rung.machine!r}")
    RUNGS[rung.name] = rung
    return rung


def issue_counts(bundles) -> dict[str, int]:
    counts = Counter()
    for bundle in bundles:
        for engine, slots in bundle.items():
            counts[engine] += len(slots)
    return {engine: counts[engine] for engine in ENGINES}


def _executed(program: dict | None) -> bool:
    return bool(program) and program.get("cycles") is not None and program.get("cycles_kind") == "executed"


def verdict(outcome: Outcome | dict | None, rung: Rung) -> str:
    """The rung's verdict from both programs and both kinds.

    Only a compiler-built native against a non-control reference, both with proved timing, gets a
    bare MATCH / BEAT / LOSE. Otherwise the first word says why it is not that (HAND-WRITTEN,
    CONTROL-ONLY, NOT PROVED), so a gate that reads only the first word cannot take it as a pass."""
    if isinstance(outcome, Outcome):
        outcome = asdict(outcome)
    native = outcome.get("native") if outcome else None
    reference = outcome.get("reference") if outcome else None
    if not _executed(native):
        return "NO-NATIVE"
    if not _executed(reference):
        return "NO-REFERENCE"
    unproved = [
        f"{side} CP-SAT {program['solver_status']}"
        for side, program in (("native", native), ("reference", reference))
        if program.get("solver_status", "") not in ("", "OPTIMAL")
    ]
    if unproved:
        return f"NOT PROVED ({'; '.join(unproved)})"
    delta = native["cycles"] - reference["cycles"]
    text = "MATCH" if delta == 0 else (f"BEAT by {-delta}" if delta < 0 else f"LOSE by {delta}")
    qualifiers = []
    if rung.native_kind != "compiler":
        text = f"HAND-WRITTEN {text}"
        qualifiers.append(f"native is {rung.native_kind}, not the compiler")
    if rung.reference_kind == "serial-control":
        text = f"CONTROL-ONLY {text}"
        qualifiers.append("reference is a deliberately serial control, not a public kernel")
    return text + (f" ({'; '.join(qualifiers)})" if qualifiers else "")


def check_outcome(outcome: Outcome, rung: Rung) -> None:
    """Refuse an executed program not checked against the rung's machine (Program.from_bundles)."""
    for side, program in (("native", outcome.native), ("reference", outcome.reference)):
        if (
            program is not None
            and program.cycles is not None
            and program.cycles_kind == "executed"
            and program.caps != rung.caps
        ):
            raise CapacityError(
                f"{side} program was not checked against {rung.machine} "
                f"(caps {program.caps}); build it with Program.from_bundles"
            )
    if outcome.native is not None and rung.native_kind == "none":
        raise ValueError("a rung with a native program must say who built it (native_kind)")


def placeholder_outcome(rung: Rung) -> str:
    if rung.reference_kind == "none":
        return "NO-REFERENCE"
    return "NO-NATIVE"


def public_tape(n: int) -> Path:
    path = PUBLIC / f"{n}.kernel.json"
    if not path.exists():
        raise MissingInput(
            f"{path} absent: run "
            f"`uv run python -m scripts.public_kernel_archive fetch {n}` (see "
            "docs/research/public-kernels/README.md)"
        )
    return path


class MissingInput(RuntimeError):
    """A rung input (e.g. a public tape) is not in this checkout."""


class Refused(RuntimeError):
    """The native builder refused this shape (reported as REFUSED with the builder's note)."""


# ============================================================================
# Warm fragments (docs/research/blind-reduced-kernel.md, warm-reference-comparison.md)
# ============================================================================

WARM_INTERFACE = (
    "4 pointers P, 4 states S, 4 Boolean B (scratch) -> X=S^mem[P+2], C=mem[P+B]; "
    "memory read-only; 39-word compact scratch"
)


def _warm_packet(profile: str):
    def run(ctx: Context) -> Outcome:
        donor_path = public_tape(880)
        from scripts.research import blind_reduced_kernel as blind
        from scripts.research.compare_warm_reference import check_case, programs
        from scripts.research.literal_fragment import FULL, HALF, sample

        caps = FULL if profile == "full" else HALF
        fragment, ports, code = programs(donor_path, caps, profile)  # raises unless both solves are OPTIMAL
        for seed in range(ctx.cases):
            entry, memory = sample("warm-word", fragment.inputs, seed)
            check_case(fragment, ports, code, entry, memory, seed)
        checked = (
            f"scratch outputs vs oracle and literal reference, FragmentMemory frame and read "
            f"footprint, {ctx.cases} sampled entry states x 2 memory images"
        )
        result, _ = blind.schedule(blind.warm_packet(), caps, 10, workers=1)
        return Outcome(
            native=Program.from_bundles(
                code["optimized"],
                ctx,
                checked,
                solver_status="OPTIMAL",
                note="blind_reduced_kernel optimized lowering, compact 39-word layout",
            ),
            reference=Program.from_bundles(
                code["donor"],
                ctx,
                checked,
                solver_status="OPTIMAL",
                note="880 group-0 even-lane donor ops, CP-SAT retimed (optimal for its DAG)",
            ),
            bounds=[
                Bound(
                    result["lower"], "native lowering family (blind_reduced_kernel forms)", f"CP-SAT {result['status']}"
                )
            ],
        )

    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(
        Rung(
            name=f"warm-packet/{_profile}",
            family="warm-fragment",
            interface=WARM_INTERFACE,
            machine=_caps,
            contract="FragmentMemory: memory immutable, scratch outputs at fixed ports",
            native_how="scripts/research/blind_reduced_kernel.py (hand-modelled forms, CP-SAT)",
            reference_how="880 donor fragment (reduced_880_even.json) retimed by CP-SAT, compacted to 39 words",
            reference_kind="public-tape",
            native_kind="research-synth",
            run=_warm_packet(_profile),
            cost="light",
            doc="docs/research/warm-reference-comparison.md",
        )
    )


def _spec_packet(profile: str):
    def run(ctx: Context) -> Outcome:
        donor_path = public_tape(880)
        from scripts.research.compare_warm_reference import check_case, donor_program
        from scripts.research.literal_fragment import FULL, HALF, replay_case, sample, warm_memory, warm_word
        from scripts.research.spec_packet_choice import compile_choices

        caps = FULL if profile == "full" else HALF
        fragment, ports, size = warm_word()
        result, program = compile_choices(
            fragment,
            ports,
            warm_memory(ports),
            size,
            caps,
            boolean_inputs=frozenset(f"b{lane}" for lane in range(4)),
            allow_packet=True,
        )
        if program is None:
            raise RuntimeError(f"spec packet inference failed: {result}")
        donor = donor_program(donor_path, caps)  # raises unless its retiming is OPTIMAL
        for seed in range(ctx.cases):
            entry, memory = sample("warm-word", fragment.inputs, seed)
            replay_case(fragment, program, ports, size, entry, memory, benchmark="warm-word", seed=seed)
            check_case(fragment, ports, {"donor": donor}, entry, memory, seed)
        checked = f"replay vs literal scalar reference and oracle, {ctx.cases} sampled entry states"
        return Outcome(
            native=Program.from_bundles(
                program,
                ctx,
                checked,
                solver_status=result["status"],
                note="packet reads inferred from the scalar Fragment + FragmentMemory spec",
            ),
            reference=Program.from_bundles(
                donor, ctx, checked, solver_status="OPTIMAL", note="880 donor fragment, retimed"
            ),
            bounds=[Bound(result["lower"], "native lowering family (inferred choices)", f"CP-SAT {result['status']}")],
        )

    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(
        Rung(
            name=f"spec-packet/{_profile}",
            family="warm-fragment",
            interface=WARM_INTERFACE,
            machine=_caps,
            contract="FragmentMemory: memory immutable, scratch outputs at fixed ports",
            native_how="scripts/research/spec_packet_choice.py (choices inferred from a scalar spec)",
            reference_how="880 donor fragment retimed (as warm-packet)",
            reference_kind="public-tape",
            native_kind="research-synth",
            run=_spec_packet(_profile),
            doc="docs/research/spec-packet-choice.md",
        )
    )


def _group_packet(profile: str):
    def run(ctx: Context) -> Outcome:
        tape = public_tape(880)
        from scripts.research.reduced_exact import BASE, HALF, bundles, check, extract, solve
        from scripts.public_kernel_archive import verify_program

        caps = BASE if profile == "full" else HALF
        data = json.loads(tape.read_text())
        spec = json.loads((ROOT / "scripts/research/reduced_880_group.json").read_text())
        verify_program(data, {"program_sha256": spec["program_sha256"]})
        ops, edges = extract(data["instrs"], spec)
        solved = solve(ops, edges, caps, 10)
        seeds = min(ctx.cases, 128)
        check(ops, spec, solved, caps, seeds)
        program = bundles(ops, solved["times"])
        return Outcome(
            reference=Program.from_bundles(
                program,
                ctx,
                f"donor-vs-retimed scratch and memory equality + 880-full-packet oracle, {seeds} seeds",
                solver_status=solved["status"],
                note="880 group-0 ops (8 packet loads, 8 root XORs, 2 vselects), retimed",
            ),
            bounds=[Bound(solved["lower_bound"], "reference fixed DAG", f"CP-SAT {solved['status']}")],
        )

    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(
        Rung(
            name=f"880-group-packet/{_profile}",
            family="warm-fragment",
            interface="8 pointers, 8 states, 8 Booleans -> X=S^mem[P+2] (8 lanes), C=mem[P+B] (8 lanes); memory read-only",
            machine=_caps,
            contract="memory immutable; observables at the donor's scratch words",
            native_how="MISSING: no native synthesis of the full 8-lane group (W4)",
            reference_how="scripts/research/reduced_exact.py on reduced_880_group.json",
            reference_kind="public-tape",
            native_kind="none",
            run=_group_packet(_profile),
            needs="native: extend blind_reduced_kernel.warm_packet to 8 lanes (W4)",
            doc="docs/research/reduced-exact-packet.md",
        )
    )


def _bank_handoff(ctx: Context) -> Outcome:
    from scripts.research import blind_reduced_kernel as blind

    result = blind.run("bank-handoff", "full", 10, ctx.cases, workers=1, emit_program=True)
    if "program" not in result:
        raise RuntimeError(f"bank-handoff did not place: {result}")
    return Outcome(
        native=Program.from_bundles(
            result["program"]["bundles"],
            ctx,
            f"routed XOR and cover store vs semantic oracle, {ctx.cases} cases",
            solver_status=result["status"],
        ),
        bounds=[Bound(result["lower"], "native lowering family", f"CP-SAT {result['status']}")],
    )


register(
    Rung(
        name="bank-handoff/full",
        family="warm-fragment",
        interface="X = H ^ (H&1 ? R : L) over 8 lanes; optional cover store of Q at B-1+(H0&1)",
        machine="full 12/6/2/2/1",
        contract="FragmentMemory with one writable cover window",
        native_how="scripts/research/blind_reduced_kernel.py --benchmark bank-handoff",
        reference_how="none: the 861 cut has different live-ins and frame (no donor timing)",
        reference_kind="none",
        native_kind="research-synth",
        run=_bank_handoff,
        needs="reference: a public D5->D6 fragment re-cut to this interface",
        doc="docs/research/blind-reduced-kernel.md",
    )
)


# ============================================================================
# NW-A: one group's child-select consumer (docs/research/child-select-consumer.md)
# ============================================================================

GRADED_895 = ROOT / "artifacts" / "address-contracts" / "graded.kernel.json"
GRADED_895_SHA256 = "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23"
NWA_INTERFACE = (
    "one group, round r: live-ins P (record address), S (round r-1 state), T (round r-1 hash "
    "output), B (branch bit) per lane -> X=S^root(P), Y=T^child(P,B) (round r hash input); "
    "record layout and placement are the lowering's own; T released at cycle 8, B at 9"
)
NWA_SITES = {"r4-g0": (4, 0), "r6-g0": (6, 0), "r15-g1": (15, 1)}


def graded_895() -> Path:
    import hashlib

    if not GRADED_895.exists():
        raise MissingInput(
            f"{GRADED_895} absent: run `uv run python -m scripts.verify_address_execution_contracts "
            "--out artifacts/address-contracts` (needs the native extension) or copy the graded 895 "
            "kernel there"
        )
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
            checked = (
                cs.check_rewrite(frag, solved["times"], cases)
                if which == "rewrite"
                else cs.check_tape(frag, solved["times"], cases)
            )
            sides.append((frag, solved, code, checked))
        (nf, ns, nc, nchk), (rf, rs, rc, rchk) = sides
        note = {
            "today": "graded 895 slice: pack-XOR (both arms XORed, one vselect)",
            "rewrite": "hand lowering of the overlap form on child-first records; no compiler emission yet",
        }
        return Outcome(
            native=Program.from_bundles(
                nc, ctx, nchk, cycles=ns["upper_bound"], solver_status=ns["status"], note=note[native_side]
            ),
            reference=Program.from_bundles(
                rc,
                ctx,
                rchk,
                cycles=rs["upper_bound"],
                solver_status=rs["status"],
                note=f"{donor} slice, retimed (CP-SAT optimal for its fixed placement)",
            ),
            bounds=[
                Bound(ns["lower_bound"], "native program's fixed DAG and placement", f"CP-SAT {ns['status']}"),
                Bound(rs["lower_bound"], "reference fixed DAG and placement", f"CP-SAT {rs['status']}"),
            ],
        )

    return run


for _site in NWA_SITES:
    for _native, _donor in (("today", 880), ("rewrite", 880), ("today", 864)):
        for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
            register(
                Rung(
                    name=f"nwa/{_site}/{_native}-vs-{_donor}/{_profile}",
                    family="nwa-child-select",
                    native_kind="research-synth" if _native == "today" else "hand-emitter",
                    interface=NWA_INTERFACE,
                    machine=_caps,
                    contract="memory immutable; tape slices replayed against the full run's per-op writes",
                    native_how=(
                        "graded 895 tape slice (scripts/research/child_select_fragment.py)"
                        if _native == "today"
                        else "child_select_fragment.rewrite_program (hand lowering, child-first records)"
                    ),
                    reference_how=f"{_donor} tape slice, same harness",
                    reference_kind="public-tape",
                    run=_nwa(_site, _native, _donor, _profile),
                    cost="light",
                    doc="docs/research/child-select-consumer.md",
                )
            )


LOADED_INTERFACE = (
    "steady state, blocks of 8 groups: per group h1=H(Z), h2=H(h1), R3 record address, root XOR, "
    "h3, bit, child select + XOR, h4 [two sites: + R5 address, root XOR, h5, bit, R6 child, h6]; "
    "cycles = executed cycles per extra block (32 vs 24 groups)"
)
LOADED_SITES = {"1site": 1, "2site": 2}
# flow background per group making native's FLOW share match the graded 895's (846 / 895)
LOADED_BACKGROUND = {"1site": ((0, 0), (2, 0)), "2site": ((0, 0), (3, 0), (3, 12))}
# (flow, store) background per group. Store 12 stands for the kernel's STORE demand around R6
# (the R7 grandchild bank's 1,024 scalar stores land there): without it the rung flattered the
# memory route (77 vs 78), which lost 932/933/988 against 895 at 16 rounds.
LOADED_PAIRS = {
    "1site": (("native-today", "880-form"), ("rewrite-overlap", "880-form"), ("native-today", "864-form")),
    "2site": (
        ("native-today", "864-form"),
        ("rewrite-overlap", "864-form"),
        ("rewrite-route6", "864-form"),
        ("native-route6", "864-form"),
        ("864-route6", "864-form"),
    ),
}


def _nwa_loaded(sites: int, background: tuple, native: str, reference: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research import child_select_loaded as cl

        flow, store = background
        # only the as-built rows (store background) model the compiler's shared bank; the others
        # are the design target with a bank per routed group
        sides = [
            cl.marginal(name, sites, flow, store_background=store, shared_bank=bool(store))
            for name in (native, reference)
        ]
        progs = []
        for name, side in zip((native, reference), sides):
            if "code" not in side:  # a shared-bank bound that the packing does not execute
                progs.append(None)
                continue
            per = side["per_block"]
            prog = Program.from_bundles(
                side["code"],
                ctx,
                side["checked"],
                cycles=side["marginal"],
                note=f"{name}: cycles = II per 8-group block {side['ii']} (floor {side['ii_floor']}, "
                f"attained); issue counts per 8-group block, every shiftable op counted as VALU "
                f"(the 32-group program was capacity-checked); lanes per block {per['lanes']}",
            )
            # same unit as the cycles: one 8-group block (from_bundles counted the whole program)
            prog.issues = {
                "alu": per["alu"],
                "valu": per["valu_fixed"] + per["shiftable"],
                "load": per["load"],
                "store": per["store"],
                "flow": per["flow"],
            }
            progs.append(prog)
        return Outcome(
            native=progs[0],
            reference=progs[1],
            bounds=[
                Bound(
                    sides[0]["ii_floor"], "native program's per-block demand (capacity floor, attained)", "arithmetic"
                ),
                Bound(sides[1]["ii_floor"], "reference per-block demand (capacity floor, attained)", "arithmetic"),
            ],
        )

    return run


for _site, _n in LOADED_SITES.items():
    for _bg in LOADED_BACKGROUND[_site]:
        _tag = f"bg{_bg[0]}" + (f"s{_bg[1]}" if _bg[1] else "")
        for _native, _ref in LOADED_PAIRS[_site]:
            register(
                Rung(
                    name=f"nwa-loaded/{_site}/{_tag}/{_native}-vs-{_ref}",
                    family="nwa-child-select",
                    native_kind="hand-emitter",
                    interface=LOADED_INTERFACE
                    + (
                        f"; per group {_bg[0]} extra vselects and {_bg[1]} extra stores stand for the rest of the kernel's "
                        "FLOW and STORE; routed groups share one bank (AS BUILT: the compiler's route lowering)"
                        if _bg[1]
                        else (
                            f"; per group {_bg[0]} extra vselects stand for the rest of the kernel's FLOW"
                            if _bg[0]
                            else ""
                        )
                        + "; STORE otherwise free, a bank per routed group (DESIGN TARGET for the route, not the build)"
                    ),
                    machine="full 12/6/2/2/1",
                    contract="values in scratch vs Python oracle; scratch enlarged (placement not binding)",
                    native_how=f"scripts/research/child_select_loaded.py {_native}",
                    reference_how=f"{_ref}: the public consumer and address forms re-emitted at this shape",
                    reference_kind="public-motif",
                    run=_nwa_loaded(_n, _bg, _native, _ref),
                    cost="light",
                    doc="docs/research/child-select-consumer.md",
                )
            )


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
    return Outcome(
        reference=Program(
            span,
            issues,
            "retained slots replayed warm vs independent frozen traversal, seeds 1/123/9241",
            cycles_kind="uncompacted-span",
            note=f"{span} occupied ticks of PCs {rows[0]['first_pc']}-{rows[0]['last_pc']}; not compacted",
        )
    )


register(
    Rung(
        name="kiet865-d5d6-group0",
        family="public-fragment",
        interface="865 group 0 D5/D6 child window: packet VLOADs + VSELECTs -> hash-input mixes (no stores)",
        machine="full 12/6/2/2/1",
        contract="read-only; mixes vs frozen reference traversal",
        native_how="MISSING (W5)",
        reference_how="scripts/research/kiet865_child_window.py on the 865 tape",
        reference_kind="public-tape",
        native_kind="none",
        run=_kiet865_group0,
        cost="light",
        needs="native: a 4-word-record D5/D6 lowering for the same live-ins; reference: a compacted (retimed) window",
        doc="docs/research/kiet865-deep-cut.md",
    )
)


def _p861_slice(preset: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research.public_reference_reducer import PRESETS, reduce_seed, replay

        tape = json.loads(public_tape(861).read_text())
        seeds = range(min(ctx.cases, 8))
        cases = [reduce_seed(tape, PRESETS[preset], seed) for seed in seeds]
        for case in cases:
            replay(case)
        instrs = cases[0]["kernel"]["instrs"]
        return Outcome(
            reference=Program(
                len(instrs),
                issue_counts(instrs),
                f"reduced replay vs donor trace and reference mix, seeds 0..{len(cases) - 1}",
                cycles_kind="uncompacted-span",
                note="retained physical bundles of the 861 tape, not compacted",
            )
        )

    return run


for _preset in ("d5-d6-group0", "d5-d6-group1-tail"):
    register(
        Rung(
            name=f"861-{_preset}",
            family="public-fragment",
            interface=f"861 physical cut {_preset}: exported scratch/memory live-ins -> hash-input mix",
            machine="full 12/6/2/2/1",
            contract="donor-derived boundary (physical ABI of the 861)",
            native_how="MISSING (W5)",
            reference_how="scripts/research/public_reference_reducer.py reduce/replay",
            reference_kind="public-tape",
            native_kind="none",
            run=_p861_slice(_preset),
            needs="native: lowering on the same exported boundary; reference: a compacted retiming",
            doc="docs/research/public-861-reference-reducer.md",
        )
    )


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
            raise Refused(f"native builder refused: {row.get('last_error')}")
        tape = json.loads((out / row["kernel"]).read_text())
        return Outcome(
            native=Program.from_bundles(
                tape["instrs"],
                ctx,
                "PROVED (dataflow replay) + PASSED (values only); both layouts, seeds 123/9241, frame outside index",
                cycles=row["cycles"],
                note=f"greedy; allocated scratch {row['allocated_scratch_words']}",
            )
        )

    return run


for _h, _b, _r in COLD_SHAPES:
    for _mode in ("base", "packet"):
        register(
            Rung(
                name=f"cold/h{_h}-b{_b}-r{_r}/native-{_mode}",
                family="cold-kernel",
                interface=f"cold root-start kernel h{_h}/b{_b}/r{_r}: raw tree, zero indices, values -> final values",
                machine="full 12/6/2/2/1",
                contract="graded values-only (both header layouts, frame outside index)",
                native_how=f"generate_ssa_kernel.py --use-greedy, reduced_full_kernels mode {_mode}",
                reference_how="none: public builders assert h10/b256/r16 (880, 865) or are fixed tapes (861, 864)",
                reference_kind="none",
                native_kind="compiler",
                run=_cold_native(_h, _b, _r, _mode),
                cost="medium",
                needs="reference: a public-style (880/864 motif) cold emitter at this shape",
                doc="docs/research/reduced-full-kernels.md",
            )
        )


def _packet_machine(height: int, batch: int, profile: str, overlap: bool):
    def run(ctx: Context) -> Outcome:
        from scripts.research.reduced_packet_machine import HALF, STANDARD, run as build

        caps = STANDARD if profile == "standard" else HALF
        row, code = build(height, batch, overlap, caps, (1, 7, 123, 9241))
        return Outcome(
            native=Program.from_bundles(
                code,
                ctx,
                "whole memory vs reference_kernel2, local and frozen layouts, seeds 1/7/123/9241",
                cycles=row["cycles"],
                note=f"form {row['form']}; readout-only bounds in the doc cover the readout region, not the kernel",
            )
        )

    return run


for _h, _b in ((4, 8), (6, 16)):
    for _profile in ("standard", "half"):
        for _overlap in (False, True):
            _form = "half-select" if _overlap else "packed"
            register(
                Rung(
                    name=f"packet-machine/h{_h}-b{_b}-{_profile}-{_form}",
                    family="cold-kernel",
                    interface=f"cold kernel h{_h}/b{_b}/r{_h + 1}, full memory image (values and indices)",
                    machine="full 12/6/2/2/1" if _profile == "standard" else "half 6/3/1/1/1",
                    contract="whole final memory equals reference_kernel2",
                    native_how="scripts/research/reduced_packet_machine.py (hand emitter)",
                    reference_how="none",
                    reference_kind="none",
                    native_kind="hand-emitter",
                    run=_packet_machine(_h, _b, _profile, _overlap),
                    needs="reference: public-style emitter at this shape",
                    doc="docs/studies/reduced-packet-machines.md",
                )
            )


def call_isolated(target: str, *args):
    """Call ``module:function(*args)`` in a fresh interpreter and return its JSON result.

    For a rung whose two sides need libraries that must not share a process (the native
    extension and Python OR-Tools)."""
    module, function = target.split(":")
    code = (
        "import json, sys, importlib; f = getattr(importlib.import_module(sys.argv[1]), sys.argv[2]); "
        "print(json.dumps(f(*json.loads(sys.argv[3]))))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, module, function, json.dumps(args)], cwd=ROOT, capture_output=True, text=True
    )
    if proc.returncode:
        raise RuntimeError(f"{target} failed: {proc.stderr.strip().splitlines()[-1:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _public_bank(height: int, batch: int, banked: bool):
    def run(ctx: Context) -> Outcome:
        from scripts.research.reduced_public_bank import build
        from solver.count_bounds.replay import simulate_samples

        seeds = (123, 9241, 2392, 1)
        checked = "values, indices and frame vs reference, both layouts, seeds 123/9241/2392/1"
        native = call_isolated("scripts.research.reduced_public_bank:native_control", height, batch)
        native_sim = simulate_samples(native, seeds=seeds)
        matched, _, _ = build(height, batch, banked=banked)
        matched_sim = simulate_samples(matched, seeds=seeds)
        return Outcome(
            native=Program.from_bundles(
                native["instrs"],
                ctx,
                checked,
                cycles=native_sim["cycles"],
                note="native greedy, per-yield-wrapped contract",
            ),
            reference=Program.from_bundles(
                matched["instrs"],
                ctx,
                checked,
                cycles=matched_sim["cycles"],
                note="861 child-slice semantics re-implemented, deliberately serial",
            ),
        )

    return run


for _h, _b in ((6, 8), (7, 16)):
    for _banked in (False, True):
        register(
            Rung(
                name=f"public-bank/h{_h}-b{_b}/{'bank' if _banked else 'scratch'}",
                family="cold-kernel",
                interface=f"cold kernel h{_h}/b{_b}/r{_h + 1}: values, indices and frame",
                machine="full 12/6/2/2/1",
                contract=(
                    "full output (values + indices), frame preserved; final memory only: both sides run with "
                    "pauses disabled (simulate_samples, enable_pause=False), so per-yield states are not observed"
                ),
                native_how="kernel_build_args.build_kernel_with_args greedy (per-yield-wrapped)",
                reference_how=(
                    "reduced_public_bank.build: 861 child-slice semantics re-implemented, deliberately "
                    "serial (not the 861 tape)"
                ),
                reference_kind="serial-control",
                native_kind="compiler",
                run=_public_bank(_h, _b, _banked),
                cost="medium",
                doc="docs/research/reduced-public-bank.md",
            )
        )


# ============================================================================
# Placeholders: interfaces with no runnable side yet (fill them, keep the names)
# ============================================================================

PLACEHOLDERS = (
    (
        "startup/first-bundles",
        "fragment",
        "cold entry: frozen header + raw memory -> the constants, broadcasts and pointers round 0 needs",
        "first 6 cycles idle: 24.375 eq (895) vs 7.875 eq (880), R/frontier-capacity.md",
        "a FragmentMemory spec of the round-0 live-ins, the 880 first bundles retimed as reference (W2)",
    ),
    (
        "drain/final-stores",
        "fragment",
        "last hash output of each group in scratch -> 32 value VSTOREs",
        "last 6 cycles idle: 18 eq (895) vs 14.5 eq (880)",
        "a tail cut of the 880 and 895 tapes with the same live-ins (W2)",
    ),
    (
        "shallow/d0-d2",
        "fragment",
        "cached D0-D2 selects for one group: state, path bits, cached nodes -> mixed state",
        "no isolated measurement",
        "880 R0-R2 group-0 cut via reduced_exact + a native lowering (W4)",
    ),
    (
        "deep/d5-d9-readout",
        "fragment",
        "D5-D9 record readout for one group (4-word stride records, d5 anchor carry, d8 from d7 packet)",
        "portable cone 5,314 lanes vs 861 3,130 (R/d5-d9-slot-budget.md)",
        "compacted 861/864/865 group cut (reducer + retime) and a native record lowering (W5)",
    ),
    (
        "d10/scalar-payload",
        "fragment",
        "D9 state + index -> D10 node payload landed for the hash",
        "endpoint replay 0 marginal issues (R/d5-d9-boundary.md)",
        "864/865 D10 cut and native terminal form (W6)",
    ),
    (
        "hash/boundary-c5-tail",
        "fragment",
        "hash input -> stored/forwarded hash output across a round boundary (C5 tail)",
        "+256 XOR lanes vs 861/864 (R/public-hash-traces.md)",
        "864 sole-reader raw-hash fold cut vs native hash tail (W3)",
    ),
)

for _name, _family, _iface, _why, _needs in PLACEHOLDERS:
    register(
        Rung(
            name=_name,
            family=_family,
            interface=_iface,
            machine="full 12/6/2/2/1",
            contract="FragmentMemory (to be fixed by whoever fills the rung)",
            native_how="MISSING",
            reference_how="MISSING",
            reference_kind="none",
            native_kind="none",
            run=None,
            needs=f"{_needs}. Motivation: {_why}",
        )
    )


# ============================================================================
# Driver
# ============================================================================


def run_child(name: str, ctx: Context) -> dict:
    if sys.flags.optimize:
        # The wrapped checks (reduced_exact.check, the reducers' replays) use `assert`.
        raise SystemExit("refusing to run a rung under PYTHONOPTIMIZE / -O: its checks use assert")
    rung = RUNGS[name]
    if rung.run is None:
        raise SystemExit(f"{name} is a placeholder: nothing to run")
    ctx = Context(out=ctx.out, cases=ctx.cases, machine=rung.machine)
    started = time.monotonic()
    try:
        outcome = rung.run(ctx)
        check_outcome(outcome, rung)
        status = "ok"
        error = ""
    except MissingInput as exc:
        outcome, status, error = Outcome(), "missing-input", str(exc)
    except Refused as exc:
        outcome, status, error = Outcome(), "refused", str(exc)
    except Exception as exc:  # noqa: BLE001 - recorded, never presented as a result
        outcome, status, error = Outcome(), "error", f"{type(exc).__name__}: {exc}"
    return {
        "rung": name,
        "status": status,
        "error": error,
        "seconds": round(time.monotonic() - started, 1),
        "verdict": verdict(outcome, rung) if status == "ok" else status.upper(),
        "outcome": asdict(outcome),
        "cases": ctx.cases,
        "native_kind": rung.native_kind,
        "reference_kind": rung.reference_kind,
    }


def run_isolated(name: str, ctx: Context) -> dict:
    result_path = ctx.out / "rungs" / (name.replace("/", "__") + ".json")
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.unlink(missing_ok=True)  # never read a previous run's result as this one's
    cmd = [
        sys.executable,
        "-m",
        "scripts.reduced_ladder",
        "--child",
        name,
        "--out",
        str(ctx.out),
        "--cases",
        str(ctx.cases),
        "--child-result",
        str(result_path),
    ]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if proc.returncode or not result_path.exists():
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
        return {
            "rung": name,
            "status": "error",
            "verdict": "ERROR",
            "outcome": asdict(Outcome()),
            "error": f"child exit {proc.returncode}: {' | '.join(tail)}",
            "cases": ctx.cases,
        }
    return json.loads(result_path.read_text())


def load_results(out: Path) -> dict:
    path = out / "results.json"
    return json.loads(path.read_text()) if path.exists() else {"rungs": {}}


def git_revision() -> str:
    proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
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


def entry_verdict(name: str, entry: dict) -> str:
    """The verdict of a saved entry, recomputed from the current registry (kinds may have been
    corrected since the run); errors, refusals and missing inputs keep their status and note."""
    if entry["status"] != "ok":
        return entry["verdict"] + (f": {entry['error'][:120]}" if entry.get("error") else "")
    return verdict(entry["outcome"], RUNGS[name])


def _fmt_measured(entry: dict | None) -> str:
    if entry is None:
        return "—"
    return f"`{entry.get('revision', '?')}` ({entry.get('cases', '?')} cases)"


def not_run_text(rung: Rung) -> str:
    needs = " (needs a scheduler_rs build)" if rung.native_kind == "compiler" else ""
    return f"not run at this revision{needs}"


def markdown_table(results: dict, names=None) -> str:
    rows = [
        "| Rung | Machine | Native kind | Native cycles | Reference cycles | Verdict | Bounds | "
        "Native ALU/VALU/LOAD/STORE/FLOW | Reference ALU/VALU/LOAD/STORE/FLOW | Ref kind | Measured at |",
        "|---|---|---|---:|---:|---|---|---|---|---|---|",
    ]
    for name in names or RUNGS:
        rung = RUNGS[name]
        entry = results["rungs"].get(name)
        if rung.run is None:
            verdict_text, native, reference, bounds, entry = "PLACEHOLDER", None, None, [], None
        elif entry is None:
            # no verdict and no number: nothing from an earlier revision is shown under this one
            verdict_text, native, reference, bounds = not_run_text(rung), None, None, []
        else:
            outcome = entry["outcome"]
            native, reference, bounds = outcome["native"], outcome["reference"], outcome["bounds"]
            verdict_text = entry_verdict(name, entry)
        bound_text = "; ".join(f"≥{b['cycles']} ({b['applies_to']}; {b['how']})" for b in bounds) or "—"
        rows.append(
            f"| `{name}` | {rung.machine.split()[0]} | {rung.native_kind} | {_fmt_cycles(native)} | "
            f"{_fmt_cycles(reference)} | {verdict_text} | {bound_text} | {_fmt_issues(native)} | "
            f"{_fmt_issues(reference)} | {rung.reference_kind} | {_fmt_measured(entry)} |"
        )
    return "\n".join(rows)


def rung_catalogue() -> str:
    lines = []
    for family in dict.fromkeys(r.family for r in RUNGS.values()):
        lines.append(f"### {family}\n")
        for rung in (r for r in RUNGS.values() if r.family == family):
            lines.append(
                f"- **`{rung.name}`** ({rung.cost}). Interface: {rung.interface}. Contract: "
                f"{rung.contract}. Native ({rung.native_kind}): {rung.native_how}. "
                f"Reference ({rung.reference_kind}): {rung.reference_how}."
                + (f" Needs: {rung.needs}." if rung.needs else "")
                + (f" Doc: `{rung.doc}`." if rung.doc else "")
            )
        lines.append("")
    return "\n".join(lines)


DOC_HEAD = """# Reduced reference ladder

Generated by `uv run python -m scripts.reduced_ladder --write-doc docs/research/reduced-ladder.md` from
`artifacts/reduced-ladder/results.json`; edit the harness (`scripts/reduced_ladder.py`), not this table.
`--check-doc` checks this file against the registry (CI: `tests/test_reduced_ladder.py`).
Skill: `.cursor/skills/use-reduced-ladder/SKILL.md`.

Each row is one rung: a fixed interface, machine and contract on which a native program and a reference program
are both executed and checked. **Cycles are executed lengths on the sampled inputs, never bounds.** Every executed
program is checked bundle by bundle against the rung's machine widths. A bound is listed only with what it covers
and the solver status that produced it (a bound on the reference's fixed graph is not a bound on the interface).
"(N span)" marks a reference that is a retained slice of a public tape replayed in its original bundles, not
a compacted program: it cannot be compared, so such rows stay NO-NATIVE / NO-REFERENCE whatever the span.
Issue counts are ALU/VALU/LOAD/STORE/FLOW slots issued. Each row was measured at its own revision ("Measured at").

**Verdicts.** A rung is closed only when the compiler matches the reference, so only a bare `MATCH` or
`BEAT by N` (compiler-built native, public or semantic reference, proved timing on both sides) is a pass.
`HAND-WRITTEN ...`: the native side is a research synthesizer (`research-synth`: hand-modelled forms and a Python
CP-SAT solve) or a hand emitter (`hand-emitter`), not the compiler; it shows that such a program exists.
`CONTROL-ONLY ...`: the reference is a deliberately serial re-implementation (`serial-control`), so the result is
not a native-vs-public measurement. `NOT PROVED (...)`: a side's timing comes from a CP-SAT solve that did not
return OPTIMAL within its limit (load-dependent), so no comparison is made. `REFUSED`: the native builder refused
the shape. Native kinds: `compiler`, `research-synth`, `hand-emitter`, `none`. Reference kinds: `public-tape` (ops
taken from a public kernel), `public-motif` (a public mechanism re-emitted at this shape), `semantic-spec`
(reference semantics only), `serial-control`, `none`.
"""


def doc_text(results: dict) -> str:
    revisions = sorted({entry.get("revision", "?") for entry in results["rungs"].values()})
    runnable = [n for n, r in RUNGS.items() if r.run is not None]
    run = [n for n in runnable if n in results["rungs"]]
    placeholders = len(RUNGS) - len(runnable)
    measured = (
        f"**{len(run)} of {len(runnable)} runnable rungs were run for this table; {len(runnable) - len(run)} "
        f"were not run and carry no verdict or number** ({placeholders} further rungs are placeholders). "
        + (
            f"Revisions in this table: {', '.join(f'`{r}`' for r in revisions)}."
            if revisions
            else "No rung has been run."
        )
    )
    return (
        DOC_HEAD + f"\n{measured}\n\n## Results\n\n" + markdown_table(results) + "\n\n## Rungs\n\n" + rung_catalogue()
    ).rstrip() + "\n"


def write_doc(path: Path, results: dict) -> None:
    path.write_text(doc_text(results))


def check_doc(text: str) -> list[str]:
    """Differences between a results doc and the registry: the catalogue section must equal
    rung_catalogue() and the results table must list exactly the registered rungs, in order."""
    problems = []
    if "\n## Rungs\n\n" not in text or "\n## Results\n\n" not in text:
        return ["missing '## Results' or '## Rungs' section"]
    catalogue = text.split("\n## Rungs\n\n", 1)[1].rstrip()
    if catalogue != rung_catalogue().rstrip():
        problems.append("the '## Rungs' catalogue differs from rung_catalogue(); regenerate with --write-doc")
    table = text.split("\n## Results\n\n", 1)[1].split("\n## ", 1)[0]
    listed = [line.split("`")[1] for line in table.splitlines() if line.startswith("| `")]
    if listed != list(RUNGS):
        missing, extra = set(RUNGS) - set(listed), set(listed) - set(RUNGS)
        problems.append(
            f"results table rungs differ from the registry (missing {sorted(missing)}, "
            f"unregistered {sorted(extra)}, or out of order)"
        )
    return problems


def select(args) -> list[str]:
    if args.rung:
        unknown = [n for n in args.rung if n not in RUNGS]
        if unknown:
            raise SystemExit(f"unknown rung(s): {unknown}; see --list")
        placeholders = [n for n in args.rung if RUNGS[n].run is None]
        if placeholders:
            raise SystemExit(f"placeholder rung(s) have nothing to run: {placeholders}")
        return args.rung
    names = list(RUNGS)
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
    parser.add_argument("--check-doc", type=Path, help="check a results doc against the registry; run nothing")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    parser.add_argument("--child-result", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.cases < 1:
        parser.error("--cases must be positive")
    if args.rung and (args.family or args.prefix):
        parser.error("--rung names rungs exactly; it cannot be combined with --family or --prefix")
    out = args.out.resolve()

    if args.child:
        result = run_child(args.child, Context(out=out, cases=args.cases))
        args.child_result.write_text(json.dumps(result, indent=2) + "\n")
        return 0
    if args.list:
        for name, rung in RUNGS.items():
            state = "placeholder" if rung.run is None else rung.cost
            print(f"{name:48} {rung.family:16} {state:11} native={rung.native_kind:14} ref={rung.reference_kind}")
        return 0
    if args.check_doc:
        problems = check_doc(args.check_doc.read_text())
        for problem in problems:
            print(f"{args.check_doc}: {problem}")
        return 1 if problems else 0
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
    revision = git_revision()
    for name in names:
        entry = run_isolated(name, ctx)
        # Each entry carries its own revision, cases and time: results.json is merged per rung,
        # so rows of one table can come from different runs.
        entry.update(revision=revision, cases=args.cases, timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        results["rungs"][name] = entry
        results.pop("meta", None)  # a table-wide revision would mislabel rows from earlier runs
        (out / "results.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
        native, reference = entry["outcome"]["native"], entry["outcome"]["reference"]
        print(
            f"{name:48} {entry['verdict']:14} native={_fmt_cycles(native):>8} "
            f"reference={_fmt_cycles(reference):>10} ({entry.get('seconds', '?')}s)"
            + (f"  {entry['error']}" if entry.get("error") else ""),
            flush=True,
        )
    print()
    print(markdown_table(results, names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
