from scripts.research.group_packet_native import build


def test_spec_lowering_of_the_full_group_is_checked_and_optimal_for_its_family():
    full = build("full", cases=16)
    assert full["status"] == "OPTIMAL" and full["cycles"] == full["lower"]
    assert full["cycles"] < full["literal_cycles"] and full["packets"] == 8
    half = build("half", lanes=8, cases=8)
    assert half["cycles"] >= full["cycles"]
