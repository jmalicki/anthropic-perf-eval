"""Materialize and evaluate exact native packet-bank plans with the requested scheduler."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory


def build_packet_bank_portfolio(build, scratch_errors, kwargs):
    """Try each ranked profile and the seed with identical scheduling and scratch settings."""
    with TemporaryDirectory(prefix="packet-bank-portfolio-") as directory:
        directory = Path(directory)
        graph_path = directory / "unplaced.json"
        build(**(kwargs | {"emit_only": True, "verbose": False, "output_json": str(graph_path)}))
        discovery = json.loads(graph_path.read_text())["packet_bank_selection"]
        seed = {
            "reload_cap": discovery["seed_reload_cap"],
            "child_sites": kwargs["packet_child_shared_bank_sites"] or [],
            "source_order_route_scratch_words": discovery["seed_route_scratch_words"],
        }
        candidates = [seed, *discovery["portfolio"]]
        seen = set()
        trials = []
        failure = None
        winner = None
        for number, candidate in enumerate(candidates):
            reload_cap = candidate["reload_cap"]
            child_sites = sorted(map(tuple, candidate["child_sites"]))
            key = reload_cap, tuple(child_sites)
            if key in seen:
                continue
            seen.add(key)
            fixed = {
                "packet_grandchild_cpsat_choice": False,
                "packet_grandchild_cpsat_seed_bounded": False,
                "packet_grandchild_reload_banks": reload_cap,
                "packet_child_shared_bank_sites": child_sites,
            }
            trial = candidate | {"child_sites": child_sites}
            trials.append(trial)
            schedule_path = directory / f"trial-{number}.json"
            run_options = json.loads(kwargs["run_options_json"] or "{}") | fixed
            try:
                instructions, stats = build(
                    **(
                        kwargs
                        | fixed
                        | {
                            "output_json": str(schedule_path),
                            "export_scratch_allocation_error": False,
                            "run_options_json": json.dumps(run_options),
                        }
                    )
                )
            except scratch_errors as exc:
                # Record only the exact replay that failed. Its size and overlap
                # do not constrain any other candidate in this portfolio.
                trial.update(status="scratch-allocation-refused", reason=str(exc))
                failure = exc
                continue
            trial.update(status="allocated", cycles=stats["cycles"])
            if winner is None or stats["cycles"] < winner[1]["cycles"]:
                winner = instructions, stats, schedule_path, trial
        if winner is None:
            assert failure is not None
            raise failure
        instructions, stats, schedule_path, selected = winner
        report = selected | {
            "seed": seed,
            "palettes": discovery["palettes"],
            "deterministic_time": discovery["deterministic_time"],
            "trials": trials,
        }
        stats["packet_bank_selection"] = report
        if kwargs["output_json"] is not None:
            schedule = json.loads(schedule_path.read_text())
            schedule.setdefault("run_options", {})["packet_bank_selection"] = report
            Path(kwargs["output_json"]).write_text(json.dumps(schedule) + "\n")
        return instructions, stats
