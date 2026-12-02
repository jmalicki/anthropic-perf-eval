"""Combined multi-feature builds over the greedy neighbourhood (one slot session).

    uv run python -m scripts.research.integration_run [--stage all|16|small]
        [--features features.json] [--out DIR] [--dry-run]

Features are option deltas on the 895 plan (FEATURES below, or a JSON file of the same
shape): `append` rules go after the plan's transform list (in FEATURE order), `set` options
are merged, `extend` options are list-concatenated (packet_strided_selects). Every arm is
built over the justified points of `greedy_neighbourhood` (8 settings) and must be PROVED
and PASSED; each arm records min, full list, lanes, idle lanes, LOAD/STORE/FLOW, peak
scratch, first divergence from the control, and for its best kernel the strict upstream
check, the memory-contract report (when the module exists) and the dag_windows floor.

Arms (16 rounds; fixed budget, not 2^k):
  (a) control: the plain 895 plan (must reproduce 895, instruction-list sha fcf048e9...);
  (b) all features on (one arm per dose variant);
  (c) leave-one-out from (b);
  (d) the known pairs and each plus the R15 overlap;
  (e) greedy forward: from the best of (a)-(d), add one remaining feature at a time while
      the arm's score (min, lanes, points at min) improves.
Small shapes: control and all-on at 4, 6 and 8 rounds with the shaped-greedy flags (the 895
plan is 16-round only), over the same neighbourhood; shapes where all-on loses are listed.

Any kernel below INCUMBENT that passes the strict upstream check is copied with a README to
~/.cache/anthropic-perf-eval/frontier/<cycles>/ the moment it is found.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from scripts.research.greedy_neighbourhood import PLAN, ROOT, first_divergence, neighbourhood, run_arm
from scripts.research.transform_axis import score

FRONTIER = Path.home() / ".cache" / "anthropic-perf-eval" / "frontier"
CONTROL_SHA = "fcf048e95be1"  # instruction-list digest prefix of the graded 895
KEEP_ALL = False  # --keep-all: keep every setting's kernel and scheduler JSON
INCUMBENT = 891  # docs/studies/stage1-graded-891-plan.json, pinned by tests/test_891_incumbent_pin.py (#291)

# W8 (#245), least FLOW-contended first; parity 2 = overlap consumer on child-first packets.
R15_8 = [[15, 31, 2], [15, 30, 2], [15, 26, 2], [15, 29, 2], [15, 24, 2], [15, 25, 2], [15, 27, 2], [15, 28, 2]]
R15_16 = R15_8 + [[15, 23, 2], [4, 30, 2], [4, 31, 2], [15, 16, 2], [15, 17, 2], [15, 20, 2], [15, 22, 2], [4, 20, 2]]
# W8's windowed FLOW chooser (window 32) on the 895, printed order.
W16 = [
    [15, 31, 2],
    [15, 30, 2],
    [15, 26, 2],
    [15, 29, 2],
    [15, 24, 2],
    [15, 25, 2],
    [15, 27, 2],
    [15, 28, 2],
    [4, 30, 2],
    [4, 31, 2],
    [15, 16, 2],
    [15, 17, 2],
    [15, 22, 2],
    [4, 29, 2],
    [4, 21, 2],
    [15, 21, 2],
]
R4_8 = [[4, 30, 2], [4, 31, 2], [4, 20, 2], [4, 24, 2], [4, 29, 2], [4, 21, 2], [4, 26, 2], [4, 0, 2]]

FEATURES = {
    "HR": {"append": ["header-read"]},
    "PI": {"append": ["pointer-increments"]},
    "CP": {"set": {"cached_pair_high": "broadcast"}},
    "VC": {"append": ["vector-constants"]},
    "FOLD": {"append": ["hash-tail-fold"]},
    "R15-8": {"extend": {"packet_strided_selects": R15_8}, "set": {"packet_layout": "child-first"}, "dose": "R15"},
    "R15-16": {"extend": {"packet_strided_selects": R15_16}, "set": {"packet_layout": "child-first"}, "dose": "R15"},
    "R4-8": {"extend": {"packet_strided_selects": R4_8}, "set": {"packet_layout": "child-first"}, "all_on_only": True},
    "W16": {"extend": {"packet_strided_selects": W16}, "set": {"packet_layout": "child-first"}, "extra": True},
    # W8's memory route (child_arm_banks rows [round, group, 4] + pack-xor) lost badly alone
    # (932-988 against 895; route6-32 overflows scratch): left out of the combined builds.
}
APPEND_ORDER = ["vector-constants", "hash-tail-fold", "header-read", "pointer-increments"]
PAIRS = [["HR", "PI"], ["CP", "HR"], ["R15-8"], ["R15-16"]]


def options_for(base: dict, names: list[str], features: dict) -> dict:
    opts = json.loads(json.dumps(base))
    appended = []
    for n in names:
        f = features[n]
        appended += f.get("append", [])
        opts.update(f.get("set", {}))
        for k, v in f.get("extend", {}).items():
            merged = list(opts.get(k) or [])
            merged += [x for x in v if x not in merged]  # R15-16 and R4-8 share three R4 sites
            opts[k] = merged
    appended = sorted(set(appended), key=lambda r: APPEND_ORDER.index(r) if r in APPEND_ORDER else 99)
    opts["transform"] = list(opts.get("transform") or []) + appended
    return opts


def usable(features: dict) -> dict:
    """Drop site-list features whose lists are still empty."""
    return {n: f for n, f in features.items() if all(v for v in f.get("extend", {}).values())}


def instr_sha(instrs) -> str:
    """Instruction-list sha256 of a SAVED kernel's `instrs` (what a pin test reads back)."""
    return hashlib.sha256(json.dumps(instrs, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def counts(instrs) -> dict:
    c = {e: sum(len(b.get(e, [])) for b in instrs) for e in ("alu", "valu", "load", "store", "flow")}
    return c


def finish_best(arm: str, rows: dict, out: Path, control_rows: dict | None) -> dict:
    good = {k: r for k, r in rows.items() if r.get("proved") and r.get("passed")}
    if not good:
        return {"arm": arm, "min": None, "failed": sorted(rows)}
    best_label = min(good, key=lambda k: (good[k]["cycles"], good[k]["lanes"]))
    best = good[best_label]
    instrs = best["instrs"]
    summary = {
        "arm": arm,
        "min": best["cycles"],
        "list": sorted(r["cycles"] for r in good.values()),
        "failed": sorted(k for k in rows if k not in good),
        "best_setting": best_label,
        "lanes": best["lanes"],
        "idle_lanes": best["idle_lanes"],
        "peak_scratch": best["peak_scratch"],
        **counts(instrs),
        "kernel": best["kernel"],
        "scheduler_json": best["scheduler_json"],
        "instr_sha": instr_sha(json.loads(Path(best["kernel"]).read_text())["instrs"]),
    }
    if control_rows and best_label in control_rows and "instrs" in control_rows[best_label]:
        summary["first_divergence"] = first_divergence(control_rows[best_label]["instrs"], instrs)
    strict = subprocess.run(
        ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", best["kernel"]],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    summary["strict_upstream"] = strict.returncode == 0
    if (ROOT / "scripts" / "memory_contract_report.py").exists():
        mc = subprocess.run(
            [sys.executable, "-m", "scripts.memory_contract_report", "--kernel", best["kernel"]],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        summary["memory_contract"] = mc.stdout.strip().splitlines()[-1] if mc.stdout.strip() else mc.stderr[-200:]
    else:
        summary["memory_contract"] = "unknown (scripts/memory_contract_report.py not on this branch)"
    fl = subprocess.run(
        [sys.executable, "-m", "scripts.research.endpoint_fill", best["kernel"], "--candidates", "none"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    floor_line = [l for l in fl.stdout.splitlines() if l.startswith("base")]
    summary["window_floor"] = int(floor_line[0].split()[6]) if floor_line else None
    if best["cycles"] < INCUMBENT and summary["strict_upstream"]:
        keep = FRONTIER / str(best["cycles"])
        keep.mkdir(parents=True, exist_ok=True)
        stem = f"{arm.replace('+', '_')}.{best_label.replace('/', '_')}"
        shutil.copy(best["kernel"], keep / f"{stem}.kernel.json")
        shutil.copy(best["scheduler_json"], keep / f"{stem}.ssa.json")
        (keep / f"{stem}.README.json").write_text(json.dumps({k: v for k, v in summary.items()}, indent=1))
        print(f"*** {best['cycles']} found: saved to {keep}", flush=True)
    return summary


def run_16(base_plan: dict, features: dict, out: Path, encoding: str, log, arms_only=None) -> list[dict]:
    base = dict(base_plan["build_options"], execution_contract="graded")
    points = neighbourhood(base, justified_only=True)
    results, cache = [], {}

    def arm(names: tuple) -> dict:
        key = tuple(sorted(names))
        if key in cache:
            return cache[key]
        tag = "+".join(key) or "control"
        d = out / tag
        d.mkdir(parents=True, exist_ok=True)
        opts = options_for(base, list(key), features)
        (d / "options.json").write_text(json.dumps(opts, indent=1))
        t0 = time.time()
        rows = run_arm(tag[:40], base_plan, opts, 16, d, encoding, points)
        s = finish_best(tag, rows, d, cache.get(("control-rows",)))
        s["score"] = score(rows)
        s["seconds"] = round(time.time() - t0)
        if not key:
            # Keep the control's instruction lists (copied: the rows are stripped below) so
            # every later arm records its first divergence from the control at the same setting.
            cache[("control-rows",)] = {lab: {"instrs": r["instrs"]} for lab, r in rows.items() if "instrs" in r}
        for lab, r in rows.items():
            r.pop("instrs", None)
            if not KEEP_ALL and lab != s.get("best_setting"):
                # Builds are deterministic: per-setting artifacts are reproducible, keep the best.
                for field in ("kernel", "scheduler_json"):
                    if r.get(field):
                        Path(r[field]).unlink(missing_ok=True)
        (d / "rows.json").write_text(json.dumps(rows, indent=1))
        log(s)
        results.append(s)
        cache[key] = s
        return s

    if arms_only is not None:
        for spec in arms_only:
            arm(tuple(n for n in spec.split("+") if n))
        return results
    control = arm(())
    if not str(control.get("instr_sha", "")).startswith(CONTROL_SHA) and control.get("min") == 895:
        log({"warning": "control min 895 but best kernel differs from the graded 895 instruction list"})
    names = [n for n in features if not features[n].get("all_on_only") and not features[n].get("extra")]
    doses = [n for n in names if features[n].get("dose") == "R15"] or [None]
    plain = [n for n in names if features[n].get("dose") is None]
    all_on = []
    for dose in doses:
        extra = [dose] if dose else []
        extra += [n for n in features if features[n].get("all_on_only")]
        full = plain + extra
        all_on.append(arm(tuple(full)))
        for drop in full:  # leave-one-out from that all-on arm
            arm(tuple(n for n in full if n != drop))
    r15 = [n for n in doses if n]
    for pair in PAIRS:
        if all(p in features for p in pair):
            arm(tuple(pair))
            for d in r15:
                if d not in pair and not any(features[p].get("dose") == "R15" for p in pair):
                    arm(tuple(pair + [d]))
    # (e) greedy forward step from the best so far.
    best = min(results, key=lambda s: s["score"])
    current = tuple(best["arm"].split("+")) if best["arm"] != "control" else ()
    while True:
        cands = [
            n
            for n in names
            if n not in current
            and not (features[n].get("dose") == "R15" and any(features[c].get("dose") == "R15" for c in current))
        ]
        trials = [arm(tuple(current) + (n,)) for n in cands]
        if not trials:
            break
        step = min(trials, key=lambda s: s["score"])
        if step["score"] >= best["score"]:
            break
        best, current = step, tuple(step["arm"].split("+"))
    return results


SMALL_FLAGS = dict(
    use_greedy=True,
    greedy_barriers="none",
    greedy_priority="wavefront",
    greedy_split_shift=True,
    pressure_inflation_threshold=0.95,
    greedy_load_priority="final-last",
    greedy_groups_in_flight=32,
    greedy_stagger_cycles=9,
    merge_hash_stages=True,
    index_form="mirrored",
    greedy_justify=10,
    values_only=True,
    cached_select="bits-flow",
    select_bit_source="path",
)


def run_small(features: dict, out: Path, log) -> list[dict]:
    """Control vs all-on (the features that apply without the 895 plan) at 4, 6, 8 rounds."""
    small_features = [n for n in features if not features[n].get("extend")]
    plan = {"build_options": dict(SMALL_FLAGS)}
    results = []
    for rounds in (4, 6, 8):
        points = neighbourhood(plan["build_options"], justified_only=True)
        arms = {}
        for name, names in (("control", []), ("all-on", small_features)):
            d = out / f"r{rounds}" / name
            d.mkdir(parents=True, exist_ok=True)
            opts = options_for(plan["build_options"], names, features)
            rows = run_arm(f"r{rounds}-{name}", {"build_options": opts}, opts, rounds, d, None, points)
            good = [r["cycles"] for r in rows.values() if r.get("proved") and r.get("passed")]
            arms[name] = {
                "min": min(good) if good else None,
                "list": sorted(good),
                "failed": sorted(k for k, r in rows.items() if not (r.get("proved") and r.get("passed"))),
            }
            for r in rows.values():
                r.pop("instrs", None)
            (d / "rows.json").write_text(json.dumps(rows, indent=1))
        s = {
            "rounds": rounds,
            "features": small_features,
            **arms,
            "all_on_worse": (arms["all-on"]["min"] or 10**9) > (arms["control"]["min"] or 10**9),
        }
        log(s)
        results.append(s)
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stage", choices=["all", "16", "small"], default="all")
    ap.add_argument("--features", type=Path, help="JSON {name: {append|set|extend|dose|all_on_only}}")
    ap.add_argument("--plan", type=Path, default=PLAN)
    ap.add_argument("--out", type=Path, default=ROOT / "artifacts" / "integration")
    ap.add_argument("--dry-run", action="store_true", help="print the arms that would be built")
    ap.add_argument(
        "--keep-all",
        action="store_true",
        help="keep every setting's kernel and scheduler JSON (default: each arm's best only)",
    )
    ap.add_argument("--arms", nargs="*", help="build only these arms ('+'-joined feature names; '' = control)")
    args = ap.parse_args()
    global KEEP_ALL
    KEEP_ALL = args.keep_all
    features = usable(json.loads(args.features.read_text()) if args.features else FEATURES)
    args.out.mkdir(parents=True, exist_ok=True)
    log_path = args.out / "log.jsonl"
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()

    def log(entry):
        entry = {"git_sha": sha, "argv": sys.argv, **entry}
        with log_path.open("a") as f:
            f.write(json.dumps(entry) + "\n")
        print(
            json.dumps(
                {
                    k: entry.get(k)
                    for k in (
                        "arm",
                        "rounds",
                        "min",
                        "list",
                        "lanes",
                        "idle_lanes",
                        "load",
                        "store",
                        "flow",
                        "peak_scratch",
                        "first_divergence",
                        "strict_upstream",
                        "window_floor",
                        "control",
                        "all-on",
                        "warning",
                    )
                    if k in entry
                }
            ),
            flush=True,
        )

    print("features:", list(features), flush=True)
    if args.dry_run:
        return 0
    plan = json.loads(args.plan.read_text())
    if args.stage in ("all", "16"):
        run_16(plan, features, args.out / "r16", "aa" + "b" * 30, log, args.arms)
    if args.stage in ("all", "small"):
        run_small(features, args.out / "small", log)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
