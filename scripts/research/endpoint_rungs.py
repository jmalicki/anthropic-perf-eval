"""Startup and drain window rungs for the reduced ladder (scripts/reduced_ladder.py, W1).

The endpoint question is not a standalone program yet: it is the first and last W cycles
of a full 16-round tape. These rungs therefore report **certificates, not executed
fragments**: for the native graded tape, for the same tape with the endpoint candidates of
``scripts.research.endpoint_fill`` applied, and for the public 880 / 864 tapes, the certified
lower bound on idle arithmetic lanes in the window (lane-relaxed, pooled arithmetic, scratch
RAW only) and the conditional floor it implies for that op graph. ``Program.cycles`` stays
``None`` (kind ``window-certificate``) so the ladder never turns them into a verdict.

    from scripts.research.endpoint_rungs import register_into
    register_into(reduced_ladder)          # adds startup/window-6 and drain/window-6

or standalone: ``python -m scripts.research.endpoint_rungs --native K895.json``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts.research.endpoint_fill import COMBOS, LaneDag, apply, load_ops, price

WIDTH = 6
BEST = "header+copies+vconst+c5-reassoc"
ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "artifacts" / "endpoint" / "895.kernel.json"
PUBLIC = ROOT / "artifacts" / "public-kernels"


def certificates(native: Path = NATIVE, public: Path = PUBLIC, width: int = WIDTH) -> dict:
    rows = {}
    base = LaneDag.build(load_ops(str(native)))
    rows["native"] = price(base, width)
    rows[f"native+{BEST}"] = price(apply(base, COMBOS[BEST]), width)
    for n in (880, 864):
        path = public / f"{n}.kernel.json"
        if path.exists():
            rows[f"public-{n}"] = price(LaneDag.build(load_ops(str(path))), width)
    return rows


def register_executed(ladder, timeout: float = 10.0) -> None:
    """Register the executed fragment rungs (`endpoint_fragments`): startup/4 and drain/8,
    one rung per native variant against the 880 (the binding reference; the 864 rows are in
    the doc). Cycles are executed, compacted, checked fragment lengths."""
    from scripts.research import endpoint_fragments as ef

    def make(kind, groups, variant):
        def run(ctx):
            rows = ef.startup(groups, timeout)[0] if kind == "startup" else ef.drain(groups, timeout)
            pick = lambda name: next(r for r in rows if r["program"].split(" (")[0] == name)
            prog = lambda r: ladder.Program(
                r["cycles"],
                {},
                f"executed fragment, roles checked on {sorted(r['checked'])}",
                note=f"{r['idle_lanes']} idle lanes, CP-SAT {'optimal' if r['optimal'] else 'feasible'}",
            )
            n, ref = pick(variant), pick("880")
            if not all(n["checked"].values()) or not all(ref["checked"].values()):
                raise RuntimeError("fragment check failed")
            return ladder.Outcome(native=prog(n), reference=prog(ref), note=f"{variant} vs 880")

        return run

    for kind, groups, variants in (
        ("startup", 4, ["native", "native+header", "native+header+vconst"]),
        ("startup", 8, ["native", "native+header+vconst", "native+header+vconst+chains"]),
        ("drain", 8, ["native", "native+fold"]),
    ):
        for v in variants:
            ladder.register(
                ladder.Rung(
                    name=f"{kind}/{groups}/{v}",
                    family="endpoint",
                    interface=(
                        f"cold memory -> value vectors of groups 0..{groups - 1} and the shared constant vectors"
                        if kind == "startup"
                        else "stage-4 outputs of the last 8 groups -> final value stores"
                    ),
                    machine="full 12/6/2/2/1",
                    contract="frozen7 (880 uses absolute frozen addresses: seven-word only); native also local8",
                    native_how=f"lifted 895 fragment, {v}",
                    reference_how="lifted 880 fragment",
                    reference_kind="public-tape",
                    run=make(kind, groups, v),
                    cost="light",
                    doc="docs/research/endpoint-fill.md",
                )
            )


def register_into(ladder, native: Path = NATIVE, width: int = WIDTH) -> None:
    """Register the two window rungs with W1's harness module (duck-typed API)."""

    def make(side: str):
        def run(ctx):
            rows = certificates(native, ladder.PUBLIC, width)
            idle = {k: r[f"{side}_idle"] for k, r in rows.items()}
            note = "; ".join(f"{k}: {v} idle lanes" for k, v in idle.items())
            prog = lambda k: ladder.Program(
                None,
                {},
                f"{side} {width}-cycle certificate on the {k} tape",
                cycles_kind="window-certificate",
                note=f"{idle[k]} idle lanes",
            )
            return ladder.Outcome(
                native=prog("native"),
                reference=prog("public-880") if "public-880" in idle else None,
                bounds=[
                    ladder.Bound(
                        r["floor"],
                        f"{k} fixed op graph (lane-relaxed, pooled, scratch RAW)",
                        f"dag_windows head+tail certificate, width {width}",
                    )
                    for k, r in rows.items()
                ],
                note=note,
            )

        return run

    for side, name in (("head", f"startup/window-{width}"), ("tail", f"drain/window-{width}")):
        ladder.register(
            ladder.Rung(
                name=name,
                family="endpoint",
                interface=f"{'first' if side == 'head' else 'last'} {width} cycles of the full 16-round kernel",
                machine="full 12/6/2/2/1",
                contract="frozen7 graded tape; certificate only, no executed fragment",
                native_how="graded 895 tape (and with endpoint_fill candidates)",
                reference_how="public 880 / 864 tapes",
                reference_kind="public-tape",
                run=make(side),
                cost="light",
                doc="docs/research/endpoint-fill.md",
            )
        )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--native", type=Path, default=NATIVE)
    ap.add_argument("--public", type=Path, default=PUBLIC)
    ap.add_argument("--width", type=int, default=WIDTH)
    args = ap.parse_args()
    print(json.dumps(certificates(args.native, args.public, args.width), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
