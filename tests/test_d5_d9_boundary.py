import pytest

from scripts.research.d5_d9_boundary import (
    HashEncoding,
    LeafAddress,
    TerminalGather,
    port_state_cost,
    require_reaching_lane,
    tail_fma_obstruction,
)


def test_frozen_leaf_address_is_usable_on_either_abi_at_the_proved_lane():
    for node in range(1023, 2047):
        leaf = LeafAddress(7, 17, 7 + node)
        assert leaf.for_port(7, 17) == 7 + node
        assert leaf.for_window(8, 17, 1, index_tail=6) == 7 + node


def test_rejects_address_from_wrong_abi_lane_item_and_footprint():
    last = LeafAddress(7, 17, 7 + 2046)
    with pytest.raises(ValueError, match="ABI or item"):
        last.for_port(8, 17)
    with pytest.raises(ValueError, match="ABI or item"):
        last.for_port(7, 16)
    with pytest.raises(ValueError, match="same logical leaf"):
        last.for_window(8, 17, 7, index_tail=6)
    with pytest.raises(ValueError, match="permitted"):
        last.for_window(8, 17, 1, index_tail=5)
    with pytest.raises(ValueError, match="outside"):
        LeafAddress(7, 17, 7 + 2047)
    with pytest.raises(ValueError, match="outside"):
        LeafAddress(7, 17, 7 + 1022)


def test_scalar_terminal_edit_uses_exact_payload_destination():
    for lane in (6, 7):
        port = TerminalGather(3, (10, "load", 0), lane, (9, "valu", 0), (11, "alu", 0))
        assert port.scalar_slot(["vload", 40, 20]) == ["load", 40 + lane, 20]
        with pytest.raises(ValueError, match="VLOAD"):
            port.scalar_slot(["load", 40, 20])


def test_new_payload_lane_must_reach_the_consumer_before_the_bundle():
    source = (5, "load", 0)
    overwrite = (7, "alu", 0)
    writes = {23: {5: source, 7: overwrite}}
    require_reaching_lane(writes, 23, 7, source)
    with pytest.raises(ValueError, match="does not reach"):
        require_reaching_lane(writes, 23, 8, source)
    with pytest.raises(ValueError, match="does not reach"):
        require_reaching_lane(writes, 23, 5, source)


def test_c5_is_priced_only_for_the_replaced_restoration():
    native = {
        "header": 7,
        "tails": [
            {"round": 8, "item": 0, "encoding": HashEncoding.LAZY, "restore": [{"owner": "replaced"}]},
            {"round": 9, "item": 0, "encoding": HashEncoding.LAZY, "restore": [{"owner": "retained"}]},
        ],
    }
    rows = [{"round": rnd, "item": 0, "kind": "tail true from e^C5"} for rnd in (8, 9)]
    donor = {"boundary": {"tails": rows}}
    assert port_state_cost(native, donor) == {
        "added_lanes": 1,
        "added_d8_lanes": 1,
        "retained_lanes": 1,
        "retained_d9_lanes": 1,
    }
    with pytest.raises(ValueError, match="coverage"):
        port_state_cost(native, {"boundary": {"tails": rows[:1]}})
    with pytest.raises(ValueError, match="multiple donor"):
        port_state_cost(native, {"boundary": {"tails": [*rows, rows[0]]}})
    rows[0]["kind"] = "branch true bit"
    with pytest.raises(ValueError, match="full hash"):
        port_state_cost(native, donor)


def test_c5_cannot_fold_into_an_affine_retune_of_the_last_fma():
    assert tail_fma_obstruction() == {
        "constraint_words": (0, 1, 4),
        "affine": 0xB55AFA4F,
        "required": 0xB55AFA57,
    }
    assert tail_fma_obstruction(0) is None
