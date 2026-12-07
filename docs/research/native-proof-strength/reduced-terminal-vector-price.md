# Reduced compiler terminal-owner vector price

The h10/b32/r3 compiler export has four mandatory terminal store owners. Its source-supported short-role shifts give a stronger all-horizon counterpart to the [reduced launch price](reduced-launch-vector-price.md):

```text
6 M + S − K − shift_5 − shift_6 − shift_7
          − shift_200 − shift_202 − shift_204 − shift_206 ≥ 186
```

All identifiers and constants come from this compiler export, whose checked-symmetry model and original objective are described in the [source archive](../reduced-choice-clock/README.md). The full native theorem has different owners and a different right-hand side.

## Source geometry and proof

The source-relative checker finds four distinct mandatory store clocks, `c207` through `c210`. Its terminal candidates comprise 12 VALU issues and 96 alternative ALU lanes. Every candidate has one source-proved store owner. The four owners each have three vector opportunities when final and one when penultimate; each vector shares its original shift bit with eight matching scalar lanes. The generic source ancestry audit checks 128 positive sibling-to-lane paths. All 23 positive optional VALU issues are at least ten ticks before makespan under their original guards, so none enters the last-three-tick window. The four short-role modes are `shift_200`, `shift_202`, `shift_204`, and `shift_206`.

Let `f`, `p`, and `o` count owners at the final, penultimate, and other dates. The store capacity is two per tick, so `f ≤ 2`, `p ≤ 2`, and `f + p + o = 4`. The available vector-role credit is `C = 3 f + p`, so `C + o = 2 f + 4 ≤ 8`. A shifted short role removes one vector opportunity when its owner is terminal. A nonterminal owner can contribute at most one remaining short shift. Thus tail VALUs are at most `8 − Sshort`, where `Sshort` sums all four original short-role bits. The checker also verifies this inequality for all 1,008 date/bit combinations satisfying the store capacities.

The source has `166 − S + K` total VALU issues. The independent launch proof bounds the first four ticks by `14 − Slaunch`, and `M ≥ 23` makes that prefix disjoint from the final three ticks. The `M − 7` middle ticks each provide six VALU slots. Hence

```text
166 − S + K ≤ (14 − Slaunch) + 6 (M − 7) + (8 − Sshort).
```

Rearranging yields the displayed 186 row. The earlier 182 row used only the fact that no vector issues in the final tick: its post-prefix capacity is `6 (M − 5)`, yielding `166 + 30 − 14 = 182`. This proof uses the stronger source-owned three-tick credit and yields `166 + 42 − 14 − 8 = 186`. It does not import the full native model's 32 owners or its residual constants.

## Matched measurements

The free-root comparison retains the earlier 182 launch row in both arms; the candidate adds the source-proved 186 terminal residual row. Neither arm fixes a makespan or mode. Both probes returned `UNKNOWN` after **0.0009353242 deterministic units**, with a two-unit budget and zero branches. Both already report the same domains: residual **186–1368**, makespan **36–211**, total shifts **0–102**, optional cost **0–23**, short-shift count **0–4**, and each of the four short bits **0–1**. The added row therefore produced no reported marginal-domain improvement in this free-root test.

The unrestricted optimization pair keeps the original makespan objective and 54-cycle source hint. Both arms proved **37 / 37 OPTIMAL** at exactly **0.155089664555 deterministic units**, with **6,347 branches**, **176 conflicts**, **572,502 integer propagations**, and **1,110 LP iterations** each. The two-unit budget was not exhausted. Thus the owner-role theorem transfers to the real reduced compiler graph, but these measurements show no improvement in root domains or unrestricted proof effort. This is one seed on the archived checked-symmetry model, not a claim about other instances. [Full receipt and projected domains](reduced-terminal-vector-price-receipt.json)

## Reproduce

The count and residual variables have exact definitions and unique extensions. Their declared residual domain is `[-10000,10000]`; source domains independently bound every possible residual inside `[108,1368]`. The root diagnostic clears the objective and hint but sets no makespan or mode cutoff. The optimization comparison retains the original objective and hint. Run from the repository root under slot S.

```sh
scratch=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:docs/research/native-proof-strength:. python -m scripts.build_slot run --slot S --who reduced-terminal-owner --minutes 4 --purpose 'reduced compiler terminal residual' -- python docs/research/native-proof-strength/reduced_terminal_vector_price.py --out "$scratch/run"
```
