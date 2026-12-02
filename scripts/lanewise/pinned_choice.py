"""Construct the original and ordered-store forms for a pinned scheduling cut.

The caller supplies the cut's live-ins, fixed owner epoch, and layout attestation
for the combined bank and sink footprint. Across sites, distinct named footprints
must be disjoint, and unrelated memory accesses must be disjoint during the owner
epoch. The addresses are computed outside the cut. Stage 2 selects a form and
schedules its operations inside the cut.
"""

from __future__ import annotations

from solver.count_bounds.instance import VEC


def pack_select_choice(site, *, state, pred, true_words, false_words, base, bank_lanes, sink_lanes, window, readers=()):
    """One pack-XOR select whose leased window may also serve other sites."""
    if len(true_words) != VEC or len(false_words) != VEC or len(bank_lanes) != VEC:
        raise ValueError("pack select requires eight lane words per arm and eight bank addresses")

    xors = [
        dict(id=f"x{arm}{lane}", engine="alu", words=1, preds=[state, word])
        for arm, payload in (("T", true_words), ("F", false_words))
        for lane, word in enumerate(payload)
    ]
    select = dict(id="sel", engine="flow", words=VEC, preds=[pred] + [x["id"] for x in xors])

    ptr = dict(id="ptr", engine="flow", words=VEC, preds=[pred, *bank_lanes, sink_lanes])
    defaults = [
        dict(id=f"D{lane}", engine="store", words=0, preds=[address, word])
        for lane, (address, word) in enumerate(zip(bank_lanes, false_words))
    ]
    overrides = [
        dict(id=f"O{lane}", engine="store", words=0, preds=["ptr", word, f"D{lane}"])
        for lane, word in enumerate(true_words)
    ]
    reload = dict(id="R", engine="load", words=VEC, preds=[base] + [x["id"] for x in defaults + overrides])
    xor = dict(id="X", engine="valu", words=VEC, shiftable=True, preds=["R", state])

    return dict(
        id=str(site),
        cohort_key="pack_select",
        baseline="a",
        readers=list(readers),
        alts={
            "a": dict(ops=[*xors, select], out="sel"),
            "mF": dict(
                ops=[ptr, *defaults, *overrides, reload, xor],
                out="X",
                lease={"window": window, "from": [x["id"] for x in defaults], "to": "R"},
            ),
        },
    )
