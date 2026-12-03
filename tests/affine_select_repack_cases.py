"""Exercise paired-layout affine recipes and the exact FLOW-only model."""

from itertools import combinations, permutations, product

from scripts.research.affine_select_repack import affine_terms, arithmetic_options, flow_calendar
from verification.memory_alias import AliasTerms


def test_affine_select_uses_the_exact_lane_specific_delta():
    terms = AliasTerms()
    scratch = [terms.const(0)] * 1536
    for lane in range(8):
        bit = terms.binop("&", terms.mem(terms.const(24 + lane)), terms.const(1))
        base = terms.mem(terms.const(40 + lane))
        delta = terms.const(2 * lane + 2)
        scratch[8 + lane] = bit
        scratch[16 + lane] = terms.binop("+", base, delta)
        scratch[24 + lane] = base
        scratch[32 + lane] = delta
    operands = ["vselect", 48, 8, 16, 24]
    assert ("multiply_add", 48, 8, 32, 24) in arithmetic_options(terms, affine_terms(terms), scratch, operands)
    scratch[32] = terms.const(7)
    assert ("multiply_add", 48, 8, 32, 24) not in arithmetic_options(terms, affine_terms(terms), scratch, operands)
    scratch[8] = terms.mem(terms.const(90))
    assert not arithmetic_options(terms, affine_terms(terms), scratch, operands)


def test_flow_calendar_matches_exhaustive_unit_placements_with_fixed_neighbors():
    flows = {0, 1, 2}
    horizon = 3
    anchors = list(range(horizon))
    domains = [(lo, hi) for lo in anchors for hi in anchors if lo <= hi]
    links = list(combinations(sorted(flows), 2))
    for windows in product(domains, repeat=len(flows)):
        for active in product((False, True), repeat=len(links)):
            starts = [1] * len(flows) + anchors
            preds: list[dict[int, int]] = [{} for _ in starts]
            for j, (lo, hi) in enumerate(windows):
                preds[j][len(flows) + lo] = 0
                preds[len(flows) + hi][j] = 0
            for (src, dst), use in zip(links, active, strict=True):
                if use:
                    preds[dst][src] = 0
            placed = flow_calendar(preds, starts, flows, horizon)
            feasible = any(
                all(ticks[src] + lag <= ticks[dst] for dst, parents in enumerate(preds) for src, lag in parents.items())
                for values in permutations(anchors)
                for ticks in [(*values, *anchors)]
            )
            assert (placed is not None) == feasible
