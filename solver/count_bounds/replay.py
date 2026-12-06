"""Replay of a materialised kernel.

``implements`` (H1, H7; with ``source``, the materialised JSON must be the same emission as the
instance's source: same git_sha, same run options outside the solver/output ones, and every checked
site's SSA op has the same opcode and dep_ids): the kernel's scheduler JSON lowered each choice site the way the selected
encoding says (``select_choice``: vselect vs the multiply_add path; ``const_choice``: ``const`` vs
``add_imm``), site by site, so a kernel that ignores the selection cannot pass.
``replay`` (H2): the simulator on both header layouts and two seeds, with the problem size taken
from the kernel JSON (``forest_height``, ``batch_size``, ``rounds``, ``values_only``): the final
values are always compared, the final index array too unless the kernel says ``values_only``; then
``verification.kernel_dataflow`` against the scheduler JSON.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SEEDS = (123, 9241)


class ReplayFailure(AssertionError):
    pass


# run options that may differ between the instance's source build and the materialising build:
# they steer the solver or the output, not which SSA program is emitted (H7)
_FREE_PREFIXES = ("cpsat", "choice_restrictions", "count_", "greedy_justify", "per_section")
_FREE_KEYS = {
    "comment",
    "output_json",
    "save_kernel",
    "use_greedy",
    "use_cpsat",
    "validate",
    "seed",
    "quiet",
    "select_choice",
    "const_choice",
    "verbose",
    "bulk_move",
    "force_zero_gap",
}


def same_emission(source, scheduler, *, address_forms=False) -> list:
    """Differences (empty if none) that would make SSA ids of two scheduler JSONs not correspond:
    ``git_sha``, and any run option outside the free set."""
    diffs = []
    if source.get("git_sha") != scheduler.get("git_sha"):
        diffs.append(f"git_sha {source.get('git_sha')!r} != {scheduler.get('git_sha')!r}")
    a, b = source.get("run_options") or {}, scheduler.get("run_options") or {}
    for k in sorted(set(a) | set(b)):
        if k in _FREE_KEYS or k.startswith(_FREE_PREFIXES) or (address_forms and k == "address_forms"):
            continue
        if a.get(k) != b.get(k):
            diffs.append(f"run_options[{k}] {a.get(k)!r} != {b.get(k)!r}")
    return diffs


def implements(scheduler, encoding, require_all=False, source=None) -> dict:
    """Check the materialised scheduler JSON against ``encoding`` ({SSA op id: alternative}).

    Sites whose id is an SSA op of choice kind (select_choice / const_choice) are compared with the
    lowering the scheduler used. Other sites cannot be checked this way and are returned under
    ``unchecked`` (an error with ``require_all``). At least one checked site is required, or the check
    would be vacuous."""
    from .from_ssa import CutRefused, _source_encoding

    d = scheduler if isinstance(scheduler, dict) else json.loads(Path(scheduler).read_text())
    ssa = {str(o["id"]): o for o in d["ssa_ops"]}
    src_ssa = None
    addresses = {}
    address_sites = []
    if source is not None:  # H7: the SSA ids must denote the same program
        src = source if isinstance(source, dict) else json.loads(Path(source).read_text())
        if any(form in ("a", "b", "c", "d") for form in encoding.values()):
            from scripts.address_forms_producer import match_sites

            address_sites = match_sites(src)
            address_ids = {str(s["address"]) for s in address_sites}
            addresses = {sid: form for sid, form in encoding.items() if str(sid) in address_ids}
        diffs = same_emission(src, d, address_forms=bool(addresses))
        if diffs:
            raise ReplayFailure("materialised build is not the instance's emission: " + "; ".join(diffs[:5]))
        src_ssa = {str(o["id"]): o for o in src["ssa_ops"]}
    lowered = d["ops"]
    checked, unchecked, bad = [], [], []
    if addresses:
        from scripts.address_forms_producer import implements as implements_addresses
        from scripts.address_forms_producer import address_forms_by_dest

        try:
            implements_addresses(d, addresses, src)
        except ValueError as exc:
            raise ReplayFailure(str(exc)) from exc
        checked.extend(addresses)
        opts = d.get("run_options") or {}
        selected = address_forms_by_dest(opts.get("address_forms"), address_sites)
        by_address = {str(sid): form for sid, form in addresses.items()}
        expected = {
            site["dest"]: by_address[str(site["address"])]
            for site in address_sites
            if str(site["address"]) in by_address
        }
        if any(form != "a" and expected.get(dest) != form for dest, form in selected.items()):
            raise ReplayFailure("build changed an address form outside the selection")
        by_dest = {o["dest"]: o for o in d["ssa_ops"] if o.get("dest")}
    for sid, alt in encoding.items():
        if sid in addresses:
            continue
        so = src_ssa.get(str(sid)) if src_ssa is not None else None
        if addresses:
            op = by_dest.get(so["dest"]) if so and so.get("dest") else None
        else:
            op = ssa.get(str(sid))
        if op is None or op["opcode"] not in ("select_choice", "const_choice"):
            unchecked.append(sid)
            continue
        if src_ssa is not None:
            preds = "srcs" if addresses else "dep_ids"
            if so is None or so["opcode"] != op["opcode"] or so.get(preds, []) != op.get(preds, []):
                bad.append(f"site {sid}: SSA op differs from the instance's source (opcode/dep_ids)")
                continue
        try:
            got, _ = _source_encoding(op, lowered)
        except CutRefused as exc:
            bad.append(f"site {sid}: {exc}")
            continue
        checked.append(sid)
        if got != alt:
            bad.append(f"site {sid}: selected {alt!r}, kernel lowered {got!r}")
    if bad:
        raise ReplayFailure("kernel does not implement the selection: " + "; ".join(bad[:5]))
    if not checked:
        raise ReplayFailure("no choice site could be checked against the kernel (vacuous)")
    if unchecked and require_all:
        raise ReplayFailure(f"sites not checkable against the scheduler JSON: {unchecked[:5]}")
    return dict(checked=checked, unchecked=unchecked)


def memory_matches(mem, expected, indices_p, values_p, values_only) -> bool:
    """Final memory against the reference: everything outside the index array and, unless
    ``values_only``, the index array as well (so wrong indices cannot pass)."""
    if values_only:
        return mem[:indices_p] == expected[:indices_p] and mem[values_p:] == expected[values_p:]
    return list(mem) == list(expected)


def simulate_samples(kernel, *, seeds=SEEDS, max_steps=1_000_000, index_store_words=None) -> dict:
    """Validate both layouts; report each measured path and frozen observed max.

    No sampled maximum is a proof about unobserved inputs. A bounded number of
    executed bundles prevents a malformed jump loop from hanging the search.
    For a values-only kernel with a fixed write footprint, index_store_words
    checks that stores cover exactly that index prefix and every output value.
    """
    sys.path.insert(0, str(ROOT))
    import problem
    from solver.memory_contract.benchmark import perfect_tree_shape, require_matching_shape
    from upstream.tests import frozen_problem

    if not seeds:
        raise ValueError("at least one seed is required")
    h, b, r = kernel["forest_height"], kernel["batch_size"], kernel["rounds"]
    try:
        require_matching_shape(perfect_tree_shape(h, b, r), kernel, "kernel")
    except ValueError as exc:
        raise ReplayFailure(str(exc)) from exc
    values_only = bool(kernel.get("values_only", False))
    if index_store_words is not None and (not values_only or not 0 <= index_store_words <= b):
        raise ValueError("a fixed index write prefix requires a values-only kernel and must fit its batch")
    instrs = [{e: [tuple(o) for o in ops] for e, ops in bu.items()} for bu in kernel["instrs"]]
    samples = []
    state = random.getstate()
    try:
        for model in (problem, frozen_problem):
            for seed in seeds:
                random.seed(seed)
                forest = model.Tree.generate(h)
                inputs = model.Input.generate(forest, b, r)
                mem = model.build_mem_image(forest, inputs)
                machine = model.Machine(mem, instrs, model.DebugInfo(scratch_map={}), n_cores=model.N_CORES)
                machine.enable_pause = False
                machine.enable_debug = False
                step, count = machine.step, [0]
                written_words = set()
                if index_store_words is not None:
                    store = machine.store

                    def track_store(core, *slot):
                        store(core, *slot)
                        written_words.update(machine.mem_write)

                    machine.store = track_store

                def bounded(bundle, core):
                    count[0] += 1
                    if count[0] > max_steps:
                        raise ReplayFailure(f"execution exceeded {max_steps} steps")
                    return step(bundle, core)

                machine.step = bounded
                machine.run()
                expected = list(model.reference_kernel2(mem))[-1]
                if not memory_matches(machine.mem, expected, expected[5], expected[6], values_only):
                    raise ReplayFailure(
                        f"{model.__name__}, seed {seed}: final memory differs "
                        f"({'values' if values_only else 'values and indices'} compared)"
                    )
                sample = {"layout": model.__name__, "seed": seed, "cycles": machine.cycle}
                if index_store_words is not None:
                    expected_writes = set(range(mem[5], mem[5] + index_store_words))
                    expected_writes.update(range(mem[6], mem[6] + b))
                    outside = written_words - expected_writes
                    missing = expected_writes - written_words
                    if outside or missing:
                        raise ReplayFailure(
                            f"{model.__name__}, seed {seed}: write footprint differs "
                            f"(outside={sorted(outside)}, missing={sorted(missing)})"
                        )
                    sample.update(abi_words=mem[4], index_store_words=index_store_words, value_store_words=b)
                samples.append(sample)
    finally:
        random.setstate(state)
    frozen_max = max(s["cycles"] for s in samples if s["layout"] == frozen_problem.__name__)
    return {"cycles": frozen_max, "samples": samples, "score_kind": "sampled_frozen_max_not_proven_worst"}


def simulate(kernel) -> int:
    """Compatibility wrapper: observed maximum over the named frozen benchmark samples."""
    return simulate_samples(kernel)["cycles"]


def replay(kernel_path, scheduler_path, dataflow=True) -> dict:
    kernel = json.loads(Path(kernel_path).read_text())
    out = simulate_samples(kernel)
    out["values_only"] = bool(kernel.get("values_only", False))
    if dataflow:
        p = subprocess.run(
            [
                sys.executable,
                "-m",
                "verification.kernel_dataflow",
                "--kernel",
                str(kernel_path),
                "--scheduler",
                str(scheduler_path),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        out["dataflow"] = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else p.stderr.strip()[-200:]
        if p.returncode != 0 or "PROVED" not in p.stdout:
            raise ReplayFailure(f"kernel_dataflow: {p.stdout[-300:]}{p.stderr[-300:]}")
    return out
