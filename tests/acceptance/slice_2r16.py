"""The compiler slice's acceptance case as a Producer: 2 rounds, batch 16, --const-choice load.

Instance: the WHOLE program of a greedy incumbent, cut with ``from_ssa.cut(target="scheduler")``
(sites are its SelectChoice SSA ids; ConstChoice is fixed by ``--const-choice load``). Materialiser:
write the encoding as ``fix_not`` restrictions and build through the real pipeline
(``generate_ssa_kernel.py --choice-restrictions``: scheduler_rs CP-SAT, then lowering, address
assignment). The incumbent and every build run in subprocesses (scheduler_rs and the pip OR-Tools
package cannot share a process).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from solver.count_bounds import from_ssa
from solver.count_bounds.acceptance import Producer
from solver.count_bounds.producers import force_vector

ROOT = Path(__file__).resolve().parent.parent.parent
# v1 scope (docs/research/count_bounds_interface.md, scope rules): ConstChoice fixed, no VALU shifting,
# no declared symmetry rows when restrictions are passed
BASE = [
    "--rounds",
    "2",
    "--batch-size",
    "16",
    "--const-choice",
    "load",
    "--valu-shift",
    "valu",
    "--cpsat-symmetry-rows",
    "none",
    "-q",
]
SOLVE = [
    "--cpsat-workers",
    "1",
    "--cpsat-greedy-alap-slack",
    "none",
    "--cpsat-time-limit",
    "600",
    "--cpsat-deterministic-time",
    "500",
]


def gen(out_dir: Path, tag, extra):
    sched, kernel = out_dir / f"{tag}.json", out_dir / f"{tag}_kernel.json"
    r = subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            *BASE,
            *extra,
            "--output-json",
            str(sched),
            "--save-kernel",
            str(kernel),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if r.returncode != 0:
        raise RuntimeError(f"build {tag} failed: {r.stdout[-1500:]}{r.stderr[-1500:]}")
    return kernel, sched, r.stdout


def producer(out_dir: Path) -> Producer:
    out_dir.mkdir(parents=True, exist_ok=True)
    _, inc, _ = gen(out_dir, "incumbent", ["--use-greedy"])
    incumbent = json.loads(inc.read_text())
    total = max(o["cycle"] for o in incumbent["ssa_ops"]) + 1
    select_sites = {str(o["id"]) for o in incumbent["ssa_ops"] if o["opcode"] == "select_choice"}

    def instance():
        inst, source, rep = from_ssa.cut(incumbent, 0, total, name="slice_2r16", target="scheduler")
        inst["_source_schedule"] = source
        return inst

    def materialise(inst, encoding, schedule):
        choice = {s: a for s, a in encoding.items() if s in select_sites}
        tag = "force_" + "_".join(f"{s}-{a}" for s, a in sorted(choice.items()))
        restr = out_dir / f"{tag}.restrictions.json"
        forced = force_vector({s: "select_choice" for s in choice}, choice)
        forced.pop("scope")
        restr.write_text(json.dumps(forced))
        kernel, sched, out = gen(out_dir, tag, [*SOLVE, "--choice-restrictions", str(restr)])
        if "PROVED" not in out or "PASSED" not in out:
            raise RuntimeError(f"build {tag}: the generator's own replay did not report PROVED/PASSED")
        return kernel, sched

    return Producer(
        "slice_2r16",
        instance,
        materialise=materialise,
        source=incumbent,
        uppers=("greedy",),
        note="whole program, SelectChoice sites only, --const-choice load",
    )
