import json
from pathlib import Path

import pytest

from solver.packet_bank_portfolio import build_packet_bank_portfolio


class ScratchBudgetExceeded(RuntimeError):
    pass


def test_allocation_failure_only_rejects_the_exact_replay(tmp_path):
    proposals = [
        {"reload_cap": 3, "child_sites": [[6, 1], [6, 2]]},
        {"reload_cap": 3, "child_sites": [[6, 1], [6, 3]]},
    ]
    checked = []

    def build(**kwargs):
        assert kwargs["speculative_build"]
        assert kwargs["greedy_alt_policy"] == ("off" if kwargs.get("emit_only") else "tag")
        path = Path(kwargs["output_json"])
        if kwargs.get("emit_only"):
            assert kwargs["packet_grandchild_cpsat_choice"]
            path.write_text(
                json.dumps(
                    {
                        "packet_bank_selection": {
                            "seed_reload_cap": 4,
                            "seed_route_scratch_words": 8,
                            "palettes": 4,
                            "deterministic_time": 0.1,
                            "portfolio": proposals,
                        }
                    }
                )
            )
            return
        assert not kwargs["packet_grandchild_cpsat_choice"]
        assert kwargs["scratch_size"] == 1536
        cap = kwargs["packet_grandchild_reload_banks"]
        checked.append((cap, kwargs["packet_child_shared_bank_sites"]))
        assert kwargs["export_error_json"] is False
        if (6, 2) in kwargs["packet_child_shared_bank_sites"]:
            raise ScratchBudgetExceeded("trial exceeded scratch")
        path.write_text(json.dumps({"run_options": json.loads(kwargs["run_options_json"])}))
        return [kwargs["packet_child_shared_bank_sites"]], {"cycles": 900 if cap == 4 else 890}

    output = tmp_path / "result.json"
    instructions, stats = build_packet_bank_portfolio(
        build,
        ScratchBudgetExceeded,
        {
            "packet_grandchild_cpsat_choice": True,
            "packet_child_shared_bank_sites": [(6, 1)],
            "output_json": str(output),
            "run_options_json": "{}",
            "scratch_size": 1536,
            "greedy_alt_policy": "tag",
        },
    )
    assert checked == [(4, [(6, 1)]), (3, [(6, 1), (6, 2)]), (3, [(6, 1), (6, 3)])]
    assert instructions == [[(6, 1), (6, 3)]]
    report = stats["packet_bank_selection"]
    assert [trial["status"] for trial in report["trials"]] == [
        "allocated",
        "scratch-allocation-refused",
        "allocated",
    ]
    assert report["seed"]["child_sites"] == [(6, 1)]
    saved = json.loads(output.read_text())["run_options"]
    assert not saved["packet_grandchild_cpsat_choice"]
    assert saved["packet_grandchild_reload_banks"] == 3
    assert saved["packet_child_shared_bank_sites"] == [[6, 1], [6, 3]]


def test_portfolio_does_not_treat_other_errors_as_scratch_failures(tmp_path):
    def build(**kwargs):
        if kwargs.get("emit_only"):
            Path(kwargs["output_json"]).write_text(
                '{"packet_bank_selection":{"seed_reload_cap":4,"seed_route_scratch_words":0,"portfolio":[]}}'
            )
            return
        raise RuntimeError("unrelated compiler error")

    with pytest.raises(RuntimeError, match="unrelated compiler error"):
        build_packet_bank_portfolio(
            build,
            ScratchBudgetExceeded,
            {
                "packet_child_shared_bank_sites": [],
                "output_json": str(tmp_path / "result.json"),
                "run_options_json": "{}",
            },
        )


def test_scratch_diagnostic_is_opt_out_per_trial(tmp_path, monkeypatch):
    import scheduler_rs

    diagnostic = tmp_path / "error.json"
    diagnostic.write_text("original")
    monkeypatch.delenv("SCHEDULER_NO_EXPORT_ON_ERROR", raising=False)
    monkeypatch.setenv("SCHEDULER_EXPORT_ON_ERROR_PATH", str(diagnostic))
    options = dict(forest_height=7, n_nodes=255, batch_size=64, rounds=8, scratch_size=64, verbose=False)
    with pytest.raises(scheduler_rs.ScratchBudgetExceeded):
        scheduler_rs.build_tick_tock_kernel_ssa(**options, export_error_json=False)
    assert diagnostic.read_text() == "original"
    with pytest.raises(scheduler_rs.ScratchBudgetExceeded):
        scheduler_rs.build_tick_tock_kernel_ssa(**options)
    assert json.loads(diagnostic.read_text())["ssa_ops"]


@pytest.mark.parametrize(
    "name",
    [
        "CPSAT_EXPORT_MODEL",
        "CPSAT_EXPORT_MODEL_DIR",
        "CPSAT_EXPORT_INFEASIBLE",
        "CPSAT_WINDOW_PROBE",
        "CPSAT_REPLAY_DIR",
        "CPSAT_EXPORT_ONLY",
        "SCHEDULER_DEADLOCK_DUMP",
    ],
)
def test_portfolio_preserves_external_diagnostics(tmp_path, monkeypatch, name):
    marker = tmp_path / "caller.json"
    marker.write_text("caller sentinel")
    monkeypatch.setenv(name, str(marker))

    def unexpected(**options):
        pytest.fail("discovery or trial started")

    with pytest.raises(ValueError, match="fixed packet-bank plan"):
        build_packet_bank_portfolio(unexpected, RuntimeError, {})
    assert marker.read_text() == "caller sentinel"


@pytest.mark.parametrize("name", ["CPSAT_WINDOW_PROBE", "CPSAT_EXPORT_ONLY", "CPSAT_REPLAY_DIR"])
def test_native_speculative_build_refuses_fixed_graph_diagnostics(tmp_path, monkeypatch, name):
    import scheduler_rs

    marker = tmp_path / "caller.json"
    marker.write_text("unchanged")
    monkeypatch.setenv(name, str(marker))
    monkeypatch.setenv("CPSAT_EXPORT_MODEL", str(marker))
    with pytest.raises(ValueError, match="require a fixed packet-bank plan"):
        scheduler_rs.build_tick_tock_kernel_ssa(
            forest_height=3,
            n_nodes=15,
            batch_size=8,
            rounds=3,
            speculative_build=True,
            use_cpsat=True,
        )
    assert marker.read_text() == "unchanged"


def test_emit_only_skips_physical_portfolio():
    assert build_packet_bank_portfolio(lambda **options: options, RuntimeError, {"emit_only": True}) == {
        "emit_only": True
    }


def test_missing_selection_is_reported(tmp_path):
    def build(**options):
        Path(options["output_json"]).write_text("{}")

    with pytest.raises(ValueError, match="no eligible allocation"):
        build_packet_bank_portfolio(build, RuntimeError, {"output_json": str(tmp_path / "schedule.json")})
