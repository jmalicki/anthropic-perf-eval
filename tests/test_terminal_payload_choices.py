"""The optional footprint chooser runs in an isolated solver process."""

import multiprocessing

from scripts.select_terminal_payloads import Site, select


def test_terminal_payload_selects_a_shared_bias_epoch_and_keeps_zero():
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        assert pool.apply(select, ([Site(4, 0, 10, 17)],))["sites"] == []
        assert pool.apply(select, ([Site(4, 0, 10, 99)], 0.0))["sites"] == []
        selection = pool.apply(select, ([
            Site(4, 0, 10, 48),
            Site(4, 1, 11, 48),
            Site(4, 2, 80, 24),
        ],))
    assert selection == {"sites": [[4, 0], [4, 1]], "projected_saved_word_cycles": 62}
