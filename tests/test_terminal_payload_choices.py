"""The optional footprint chooser runs in an isolated solver process."""

import multiprocessing

from scripts.select_terminal_payloads import Site, select


def test_terminal_payload_selects_a_shared_bias_epoch_and_keeps_zero():
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        zero = pool.apply(select, ([Site(4, 0, 10, 17)],))
        undecided = pool.apply(select, ([Site(4, 0, 10, 99)], 0.0))
        selection = pool.apply(
            select,
            (
                [
                    Site(4, 0, 10, 48),
                    Site(4, 1, 11, 48),
                    Site(4, 2, 80, 24),
                ],
            ),
        )
    assert zero["status"] == "OPTIMAL" and zero["sites"] == [] and not zero["baseline_fallback"]
    assert zero["eligible_sites"] == [[4, 0]] and zero["pending_sites"] == []
    assert undecided["status"] == "UNKNOWN" and undecided["baseline_fallback"]
    assert undecided["sites"] == [] and undecided["pending_sites"] == [[4, 0]]
    assert undecided["projected_saved_word_cycles"] is None
    assert selection["status"] == "OPTIMAL" and selection["sites"] == [[4, 0], [4, 1]]
    assert selection["projected_saved_word_cycles"] == 62
