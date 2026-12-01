from scripts.research.cut_frame_effects import live_memory_words, width_cover


def test_width_cover_spans_holes_without_charging_them_as_words():
    assert width_cover([0, 1, 7, 8, 11, 16, 16, 25]) == [0, 8, 16, 25]
    assert width_cover([]) == []


def test_live_memory_counts_old_value_on_coissued_overwrite():
    producer = (1, "store", 0, 0)
    overwrite = (2, "store", 0, 0)
    selected_loads = [(1, "load", 0), (2, "load", 0), (3, "load", 0)]
    capture = {
        "memory": [0, 0, 0, 0, 7, 100, 356],
        "load_address": {
            (*selected_loads[0], 0): (356, None, "load", 0, None, False),
            (*selected_loads[1], 0): (8, None, "load", 0, producer, False),
            (*selected_loads[1], 1): (357, None, "vload", 1, None, False),
            (*selected_loads[2], 0): (8, None, "load", 0, overwrite, False),
        },
    }
    sites = {*selected_loads, producer[:3], overwrite[:3]}
    assert live_memory_words(capture, sites) == {
        "peak": 2, "prebundle_tick": 0, "versions": {"initial-values": 2},
    }
    capture["load_address"][(*selected_loads[2], 1)] = (358, None, "vload", 1, None, False)
    capture["load_address"].pop((*selected_loads[0], 0))
    assert live_memory_words(capture, sites) == {
        "peak": 3, "prebundle_tick": 2, "versions": {"initial-values": 2, "protected": 1},
    }
