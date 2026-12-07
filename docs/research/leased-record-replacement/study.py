"""Regenerate all three fast-plan arms from the same ordinary compiler input."""

import json
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from kernel_build_args import build_kernel_with_args
from scripts import emission_record_choices as adapter
from solver.count_bounds.providers import solve
from solver.emission_plan import expand_plan


def study():
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    options = plan["build_options"] | {
        "batch_size": 256,
        "forest_height": 10,
        "use_git_sha": False,
        "enable_eliminate_vbroadcast": False,
        "address_forms": {f"r3.g{i}": v for i, v in enumerate(plan["incumbent"]["address_encoding"])},
    }
    ctx = SimpleNamespace(forest_height=10, n_groups=32, rounds=16)
    rows = expand_plan(plan, ctx.rounds, ctx.n_groups, ctx.forest_height)
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "schedule.json"

        def build(opts):
            tape, stats = build_kernel_with_args(**opts, emission_plan=rows, output_json=str(path), verbose=False)
            if stats["budget_exceeded"]:
                raise ValueError("source program exceeds scratch")
            return tape, json.loads(path.read_bytes())

        def result(tape, source, opts):
            counts = {
                e: sum(len(bundle.get(e, ())) for bundle in tape) for e in ("alu", "valu", "load", "store", "flow")
            }
            return counts | adapter.verify(path, source, opts["packet_records"], tape, ctx, opts)

        tape, source = build(options)
        arms = {"existing": result(tape, source, options)}
        problem, recipes, scope = adapter.discover(source, rows=rows, options=options)
        with multiprocessing.get_context("spawn").Pool(1) as pool:
            ranking = pool.apply(solve, (problem,), {"deterministic_time": 0.1})
        for name in ("released-dense", "relative/reindexed"):
            opts, _ = adapter.candidate(("relative/reindexed",), recipes, source, options)
            if name == "released-dense":
                opts["packet_records"] = options["packet_records"]
            tape, _ = build(opts)
            arms[name] = result(tape, source, opts)
        return {"scope": scope, "ranking": ranking, "arms": arms}


if __name__ == "__main__":
    print(json.dumps(study(), indent=2, sort_keys=True))
