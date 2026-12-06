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
