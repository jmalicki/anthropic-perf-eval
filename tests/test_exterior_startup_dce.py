from types import SimpleNamespace

import pytest

from scripts.research.exterior_endpoint_work import without_successor
from scripts.research.exterior_startup_dce import price_startup


def test_startup_release_closes_over_borrowed_and_retained_inputs():
    address = (0, "load", 0)
    borrowed = (1, "load", 0)
    scratch = (2, "alu", 0)
    store = (3, "store", 0)
    replaced_reader = (4, "load", 0)
    parents = {
        address: set(),
        borrowed: {address},
        scratch: set(),
        store: {scratch},
        replaced_reader: {store},
    }
    setup = {address, borrowed, scratch, store}
    assert price_startup(parents, setup, {replaced_reader}, {borrowed}) == {scratch, store}
    assert price_startup(parents, setup, set(), {borrowed}) == set()
    with pytest.raises(ValueError, match="outstanding native import"):
        price_startup(parents, setup, {borrowed, replaced_reader}, {borrowed})


def test_last_bundle_uses_only_strict_retained_readers_and_export_ports():
    consumed = (1, "alu", 0)
    inactive = (1, "alu", 1)
    exported = (2, "valu", 0)
    abandoned = (2, "valu", 1)
    read = (2, "flow", 0)
    removed = (3, "load", 0)
    ledger = SimpleNamespace(
        parents={(*read, 0): ((*consumed, 0), (*inactive, 0)),
                 (*removed, 0): ((*abandoned, 0),)},
        capture={"parents": {(*read, 0): ((*consumed, 0),),
                             (*removed, 0): ((*abandoned, 0),)}},
    )
    issued = {consumed, inactive, exported, abandoned, read}
    assert without_successor(ledger, issued, {(*exported, 0)}) == {abandoned}
    assert without_successor(ledger, issued, {(*exported, 0)}, active_only=True) == {inactive, abandoned}
