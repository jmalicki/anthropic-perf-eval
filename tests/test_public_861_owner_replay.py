from scripts.research.public_861_owner_replay import LANES, fixture, literal


def test_two_group_literal_matches_frozen_reference_checkpoints():
    logical, _, ref, _ = fixture()
    expected = [ref[depth, lane, "val"] ^ ref[depth, lane, "node_val"]
                for depth in (6, 7) for lane in range(LANES)]
    outputs, _ = literal(logical)
    assert outputs == expected
