from pathlib import Path
import sys

import pytest

from verification.ssa_equivalence import Layout, NormTerms

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docs/research/ssa-gather-fields"))
from packed_lookup import ObservedMemory, Refused


@pytest.fixture(params=[False, True])
def observer(request):
    layout = Layout.from_params(4, 32, 2, upstream=request.param)
    terms = NormTerms(layout, layout.sample_images(4, 0), temporal_memory=True)
    ops = [{"id": i, "cycle": i, "opcode": op} for i, op in enumerate(("store", "load", "load", "load"))]
    watched = layout.indices_p
    image = ObservedMemory(terms, ops, {1: (watched,)})
    bit = terms.binop("&", terms.mem(terms.const(layout.values_p)), terms.const(1))
    return terms, image, watched, bit


def test_conditional_store_preserves_word_versions_and_source_event_order(observer):
    terms, image, watched, bit = observer
    a, b = terms.const(watched + 1), terms.const(watched + 2)
    previous_a, previous_b = image.image.load(a), image.image.load(b)
    value = terms.const(97)
    image.store(terms.select(bit, a, b), value)
    assert image.load(terms.const(watched)) == terms.mem(terms.const(watched))
    assert image.load(a) == terms.select(bit, value, previous_a)
    assert image.load(b) == terms.select(bit, previous_b, value)
    assert not image.events and image.conditional_writes == 1
    assert image.reads[1][2] == (None,)


@pytest.mark.parametrize("offset", [0, -1])
def test_conditional_store_refuses_possible_table_or_tree_alias(observer, offset):
    terms, image, watched, bit = observer
    address = terms.select(bit, terms.const(watched + 2), terms.const(watched + offset))
    with pytest.raises(Refused, match="conditional write may touch"):
        image.store(address, terms.const(1))


def test_unbounded_store_refuses_discovery(observer):
    terms, image, _, _ = observer
    unknown = terms.mem(terms.const(terms.layout.values_p))
    with pytest.raises(Refused, match="cannot establish conditional write footprint"):
        image.store(unknown, terms.const(1))
