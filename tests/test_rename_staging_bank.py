import json
import os
import sys

import pytest

from scripts.research import rename_staging_bank
from scripts.research.rename_staging_bank import optimize


def staging_program(observe_alternative):
    # Two banks are cleared on exit. Only the existing address names for the
    # alternate bank are available during the temporary's lifetime.
    code = [{"load": [["const", 10 + i, 80 + i]]} for i in range(8)]
    code += [{"load": [["const", 20, 48], ["const", 21, 112]]}, {"load": [["vload", 32, 21]]}]
    for lane in range(8):
        code.append({"flow": [["add_imm", 50 + lane, 0, 48 + lane]]})
        code.append({"store": [["store", 50 + lane, 32 + lane]]})
    if observe_alternative:
        code += [{"load": [["vload", 64, 10]]}, {"store": [["vstore", 21, 64]]}]
    code += [
        {"load": [["vload", 40, 50]]},
        {"store": [["vstore", 10, 100], ["vstore", 20, 100]]},
        {"load": [["const", 22, 144]]},
        {"store": [["vstore", 22, 40]]},
    ]
    return {"instrs": code}


def test_reuse_existing_registers_for_all_eight_bank_addresses():
    _, receipt = optimize(staging_program(False))
    assert receipt["original_base"] == 48
    assert receipt["relocated_base"] == 80
    assert len(receipt["retired_flow_ticks"]) == 8


def test_preserve_an_observed_bank():
    source = staging_program(True)
    final, receipt = optimize(source)
    assert receipt["candidates_checked"] > 0
    assert final == source


def test_cli_counts_executed_cycles(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source.json"
    output = tmp_path / "result.json"
    source.write_text(json.dumps(staging_program(False)))
    monkeypatch.setattr(sys, "argv", ["rename_staging_bank", str(source), "--output", str(output)])
    rename_staging_bank.main()
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["calendar_positions"] == receipt["input_cycles"] == 30
    assert receipt["cycles"] == 22


def test_refuse_output_link_created_during_search(tmp_path, monkeypatch):
    source = tmp_path / "source.json"
    output = tmp_path / "result.json"
    data = json.dumps(staging_program(False))
    source.write_text(data)

    def link_during_search(tape):
        os.link(source, output)
        return optimize(tape)

    monkeypatch.setattr(rename_staging_bank, "optimize", link_during_search)
    monkeypatch.setattr(sys, "argv", ["rename_staging_bank", str(source), "--output", str(output)])
    with pytest.raises(FileExistsError):
        rename_staging_bank.main()
    assert source.read_text() == data
