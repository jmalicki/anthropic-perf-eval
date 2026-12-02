import json
from pathlib import Path

import pytest

from solver.packet_bank_portfolio import build_packet_bank_portfolio


class ScratchBudgetExceeded(RuntimeError):
    pass


def test_allocation_failure_only_rejects_the_exact_replay(tmp_path):
    proposals = [
        {"reload_cap": 3, "child_sites": [[6, 1], [6, 2]]},
        {"reload_cap": 2, "child_sites": [[6, 1], [6, 3]]},
    ]
    checked = []

    def build(**kwargs):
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
        if cap == 3:
            raise ScratchBudgetExceeded("trial exceeded scratch")
        path.write_text(json.dumps({"run_options": json.loads(kwargs["run_options_json"])}))
        return [cap], {"cycles": 900 if cap == 4 else 890}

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
        },
    )
    assert checked == [(4, [(6, 1)]), (3, [(6, 1), (6, 2)]), (2, [(6, 1), (6, 3)])]
    assert instructions == [2]
    report = stats["packet_bank_selection"]
    assert [trial["status"] for trial in report["trials"]] == [
        "allocated",
        "scratch-allocation-refused",
        "allocated",
    ]
    assert report["seed"]["child_sites"] == [(6, 1)]
    saved = json.loads(output.read_text())["run_options"]
    assert not saved["packet_grandchild_cpsat_choice"]
    assert saved["packet_grandchild_reload_banks"] == 2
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
