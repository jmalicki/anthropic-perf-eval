"""Matched comparison: single-stage CP-SAT against the #301 staged pipelines, same total budget.

Arms (all on one exported fine model FULL.pb and its reference schedule SCHED.json, same seed,
same preset and workers, total deterministic budget D per arm):

- ``single``: cpsat_plain.py on FULL.pb for D.
- ``coarse``: coarse_stage.py solve (budget d1, 1 worker), apply_windows.py restrict
  (margin M), then cpsat_plain.py on the windowed model for D - (coarse dtime used).
- ``two-stage``: make_variant.py --variants no-scratch, cpsat_plain.py on it for d1, then
  make_variant.py --hint-from its solution and cpsat_plain.py on FULL.pb for D - (stage-1 dtime).
  (two_stage.sh does the same with a fix_solution_check step in between; that check is
  reported by the final solve's hint status instead.)

Every solver step runs in its own process under /usr/bin/time -l (peak RSS). Results are model
solutions of FULL.pb (cpsat_plain verifies nothing beyond CP-SAT's own status); a makespan
below the hint is not a kernel until lowered.

Usage:
  uv run python scripts/research/staged_bench.py FULL.pb SCHED.json --dtime 20 --d1 2 \
      --seeds 0,1,2 --out results.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

H = os.path.dirname(os.path.abspath(__file__))


def run(cmd: list[str], log: str) -> tuple[str, int]:
    """Run under /usr/bin/time -l; return stdout+stderr and peak RSS in bytes."""
    p = subprocess.run(["/usr/bin/time", "-l", *cmd], capture_output=True, text=True)
    out = p.stdout + p.stderr
    with open(log, "w") as f:
        f.write(" ".join(cmd) + "\n" + out)
    m = re.search(r"(\d+)\s+maximum resident set size", out)
    if p.returncode != 0:
        raise RuntimeError(f"failed ({p.returncode}): {' '.join(cmd)}; see {log}")
    return out, int(m[1]) if m else -1


def plain(model: str, dtime: float, seed: int, a, tag: str, extra: list[str] | None = None) -> dict:
    rep = f"{a.work}/{tag}.json"
    sol = f"{a.work}/{tag}.sol.json"
    cmd = [
        sys.executable,
        f"{H}/cpsat_plain.py",
        model,
        "--preset",
        a.preset,
        "--dtime",
        str(dtime),
        "--workers",
        str(a.workers),
        "--seed",
        str(seed),
        "--wall",
        str(a.wall),
        "--report",
        rep,
        "--save-solution",
        sol,
        *(extra or []),
    ]
    _, rss = run(cmd, f"{a.work}/{tag}.log")
    with open(rep) as f:
        r = json.load(f)
    r["rss"] = rss
    r["solution_path"] = sol
    return r


def first_reach(traj: list[dict], target: int) -> float | None:
    for t in traj or []:
        if t["makespan"] <= target:
            return t["dtime"]
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("full")
    ap.add_argument("sched")
    ap.add_argument("--dtime", type=float, required=True)
    ap.add_argument("--d1", type=float, required=True, help="first-stage budget")
    ap.add_argument("--bucket", type=int, default=8)
    ap.add_argument("--radius", type=int, default=3)
    ap.add_argument("--margin", type=int, default=8)
    ap.add_argument("--seeds", default="0")
    ap.add_argument("--arms", default="single,coarse,two-stage")
    ap.add_argument("--preset", default="prod")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--wall", type=float, default=1800)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    os.makedirs(a.work, exist_ok=True)
    rows = []
    for seed in map(int, a.seeds.split(",")):
        for arm in a.arms.split(","):
            tag = f"{arm}-s{seed}"
            row = dict(arm=arm, seed=seed, budget=a.dtime)
            try:
                if arm == "single":
                    r = plain(a.full, a.dtime, seed, a, tag)
                    row.update(stage1=None, final=r, dtime=r["dtime"], rss=r["rss"])
                elif arm == "coarse":
                    cj = f"{a.work}/{tag}.coarse.json"
                    out, rss1 = run(
                        [
                            sys.executable,
                            f"{H}/coarse_stage.py",
                            "solve",
                            a.sched,
                            "--model",
                            a.full,
                            "--bucket",
                            str(a.bucket),
                            "--radius",
                            str(a.radius),
                            "--dtime",
                            str(a.d1),
                            "--out",
                            cj,
                        ],
                        f"{a.work}/{tag}.coarse.log",
                    )
                    c = json.loads([ln for ln in out.splitlines() if ln.startswith("{")][-1])
                    size = [ln for ln in out.splitlines() if ln.startswith("coarse model")]
                    st1 = dict(
                        status=c["status"],
                        makespan=c.get("makespan"),
                        dtime=c["dtime"],
                        rss=rss1,
                        size=size[0] if size else None,
                    )
                    if "makespan" not in c:
                        row.update(stage1=st1, final=None, dtime=c["dtime"], rss=rss1, error="coarse found no plan")
                        rows.append(row)
                        continue
                    fw = f"{a.work}/{tag}.windowed.pb"
                    out, rss2 = run(
                        [
                            sys.executable,
                            f"{H}/apply_windows.py",
                            "restrict",
                            a.full,
                            a.sched,
                            cj,
                            "--margin",
                            str(a.margin),
                            "--out",
                            fw,
                        ],
                        f"{a.work}/{tag}.windows.log",
                    )
                    st1["windows"] = next((ln for ln in out.splitlines() if ln.startswith("windows on")), None)
                    r = plain(fw, max(0.01, a.dtime - c["dtime"]), seed, a, tag)
                    row.update(stage1=st1, final=r, dtime=c["dtime"] + r["dtime"], rss=max(rss1, rss2, r["rss"]))
                elif arm == "two-stage":
                    s1 = f"{a.work}/{tag}.s1.pb"
                    run(
                        [sys.executable, f"{H}/make_variant.py", a.full, s1, "--variants", "no-scratch"],
                        f"{a.work}/{tag}.mv1.log",
                    )
                    r1 = plain(s1, a.d1, seed, a, tag + ".s1")
                    st1 = dict(
                        status=r1["status"],
                        makespan=r1["makespan"],
                        bound=r1["bound"],
                        dtime=r1["dtime"],
                        rss=r1["rss"],
                    )
                    if r1["makespan"] is None:
                        row.update(
                            stage1=st1, final=None, dtime=r1["dtime"], rss=r1["rss"], error="no stage-1 solution"
                        )
                        rows.append(row)
                        continue
                    s2 = f"{a.work}/{tag}.s2.pb"
                    run(
                        [sys.executable, f"{H}/make_variant.py", a.full, s2, "--hint-from", r1["solution_path"]],
                        f"{a.work}/{tag}.mv2.log",
                    )
                    r = plain(s2, max(0.01, a.dtime - r1["dtime"]), seed, a, tag + ".s2")
                    row.update(stage1=st1, final=r, dtime=r1["dtime"] + r["dtime"], rss=max(r1["rss"], r["rss"]))
            except RuntimeError as e:
                row["error"] = str(e)
            rows.append(row)
            f = row.get("final") or {}
            print(
                json.dumps(
                    {k: row.get(k) for k in ("arm", "seed", "dtime", "rss", "error")}
                    | {
                        "makespan": f.get("makespan"),
                        "bound": f.get("bound"),
                        "status": f.get("status"),
                        "hint": f.get("hint_makespan"),
                        "stage1": row.get("stage1"),
                    }
                ),
                flush=True,
            )
            with open(a.out, "w") as fh:
                json.dump(rows, fh, indent=1)
    # time to reach the best makespan any arm reached for this seed
    for seed in {r["seed"] for r in rows}:
        rs = [r for r in rows if r["seed"] == seed and r.get("final") and r["final"].get("makespan") is not None]
        if not rs:
            continue
        target = max(r["final"]["makespan"] for r in rs)  # the weakest common target
        for r in rs:
            off = r["stage1"]["dtime"] if r.get("stage1") else 0.0
            t = first_reach(r["final"].get("trajectory"), target)
            r["dtime_to_common_target"] = None if t is None else round(off + t, 3)
            r["common_target"] = target
    with open(a.out, "w") as fh:
        json.dump(rows, fh, indent=1)


if __name__ == "__main__":
    main()
