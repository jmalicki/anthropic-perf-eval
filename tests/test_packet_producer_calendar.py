from scripts.research.packet_producer_calendar import choose_tile, dense_tiles, port_counts


def test_dense_tiles_preserve_all_packet_words_with_one_read_per_row():
    layouts = list(dense_tiles())
    assert len(layouts) == 2564
    assert any(min(tile.starts) < 0 for tile in layouts)
    assert any(max(tile.starts) + 8 > 12 for tile in layouts)
    for tile in layouts:
        fields = [start + port for start, ports in zip(tile.starts, tile.ports, strict=True) for port in ports]
        assert sorted(fields) == list(range(12))
        assert all(0 <= port < 8 for ports in tile.ports for port in ports)
        assert port_counts(tile) != (1, 1, 1)

    tile, report = choose_tile()
    assert port_counts(tile) == (1, 1, 3)
    assert report["minimum_parent_ports_with_fixed_children"] == 3
    assert tile.starts == (0, 2, 4, 6)
