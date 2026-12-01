import pytest

from scripts.research.blind_reduced_kernel import PACKET_COUNT, run, warm_layout


pytestmark = pytest.mark.deep


@pytest.mark.parametrize(("profile", "cycles"), [("full", 4), ("half", 5)])
def test_warm_packet_fits_tight_strided_abi(profile, cycles):
    result = run("warm-packet", profile, 5, 48, workers=1, scratch_budget=39, emit_program=True)
    assert result["status"] == "OPTIMAL"
    assert result["cycles"] == result["lower"] == cycles
    assert result["scratch"]["extent_words"] <= 39
    assert result["issues"]["load"] == PACKET_COUNT
    assert result["tested"] == 48

    program = result["program"]
    inputs = [v["addresses"] for name, v in program["scratch_inputs"].items() if name != "zero"]
    outputs = [v["addresses"][0] for v in program["scratch_outputs"]]
    spans = inputs + [outputs[:PACKET_COUNT], outputs[PACKET_COUNT:]]
    assert all(words == list(range(words[0], words[0] + 2 * PACKET_COUNT, 2)) for words in spans)
    assert sum(map(len, spans)) == len({word for words in spans for word in words})


def test_scalar_flow_only_packet_mux_costs_five_cycles_at_full_capacity():
    choices = {f"child_{lane}": "select" for lane in range(PACKET_COUNT)}
    result = run("warm-packet", "full", 5, 16, workers=1, final_forms=choices)
    assert result["cycles"] == result["lower"] == 5
    assert result["issues"] == {"alu": 4, "valu": 0, "load": 4, "store": 0, "flow": 4}


@pytest.mark.parametrize("profile", ["full", "half"])
def test_bank_handoff_fits_same_cycles_as_scratch_route(profile):
    route = run("bank-route", profile, 5, 32, workers=1)
    handoff = run("bank-handoff", profile, 5, 32, workers=1)
    assert route["cycles"] == route["lower"] == handoff["cycles"] == handoff["lower"] == 5
    assert route["issues"]["store"] == 0
    assert handoff["issues"]["store"] == 1
    assert handoff["example"]["routed_xor"] == route["example"]["routed_xor"]


@pytest.mark.parametrize(("profile", "cycles"), [("full", 4), ("half", 5)])
def test_warm_packet_fits_shared_compact_port_addresses(profile, cycles):
    layout = warm_layout(pointer=31, state=8, predicate=15, parent_xor=32, child=23)
    result = run("warm-packet", profile, 5, 48, workers=1, layout=layout, scratch_budget=39)
    assert result["cycles"] == result["lower"] == cycles
    assert result["scratch"]["extent_words"] == 39
