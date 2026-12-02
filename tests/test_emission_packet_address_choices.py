import multiprocessing

from scripts.emission_packet_address_choices import carry_bounds, propose


def test_connected_address_choices_are_bounded_by_packet_and_pointer_coverage():
    options = dict(
        index_form="mirrored",
        packet_groups=32,
        packet_levels=3,
        shallow_packet_groups=[24, 32],
        deep_pointer_mode="window-flow",
        deep_pointer_prefix=None,
    )
    starts = [0] * 8 + [28] + [0] * 7
    assert carry_bounds(options, starts) == (24, 8, 28)
    options["deep_pointer_prefix"] = starts.copy()
    options["deep_pointer_prefix"][7] = 2
    assert carry_bounds(options, starts) == (24, 8, 28)
    assert carry_bounds(options, [0] * 16) == (24, 8, 0)
    assert carry_bounds(options | {"packet_layout": "aligned"}, starts) == (0, 8, 0)


def test_cp_sat_prefers_connected_group_quotas_when_arithmetic_binds():
    slots = dict(alu=10820, valu=5427, flow=686, load=1677, store=1087)
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        packet, pointer, floor = pool.apply(propose, (32, 32, slots))
    assert (packet, pointer, floor) == (32, 32, 896)


def test_carry_candidates_drop_parent_address_forms():
    from scripts.emission_packet_address_choices import candidates

    class Pool:
        def apply(self, fn, args):
            return 1, 1, 1

    parent = dict(
        index_form="mirrored",
        packet_groups=1,
        packet_levels=3,
        shallow_packet_groups=[1, 1],
        address_forms={"123": "b"},
    )
    measured = {"pointer_start_prefix": [0] * 8 + [1] + [0] * 7, "slots": {}}
    trial, _ = next(candidates([(parent, measured)], Pool()))
    assert trial["address_forms"] is None
    assert parent["address_forms"] == {"123": "b"}
