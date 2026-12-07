# Choosing a layout for two dependent record lookups

A parent record supplies data for choosing a child record. When each SIMD lane holds independent flags, the compiler can place records so that a multiply-add extends a live parent address directly to the child address. The conventional dense representation has a different advantage when an ordinal is already live. This experiment measures when those two implementations are worth offering the scheduler.

## Address synthesis

For three bits at the parent and two more at the child, the search uses

```text
P(h,m,l)   = origin + delta*h + first[m]*(1+l)
C(h,m,l,a,b) = P(h,m,l) + second[a]*(1+b)
```

Each of eight parents needs three live words and each of 32 children needs four. The remaining words in an eight-word physical load may overlap another record. Live words must be disjoint and the ROM must cover every full physical read. A native input word supplies a signed digit in one OR. For its low bit x, the 32-bit value of (raw | -2) equals -(2-x). Negating the coefficient and using the complementary row index implements the formula. A bit-vector test checks this identity for both raw bit cases and arbitrary coefficients.

The search enumerates signed coefficient pairs, checks all live words with bit sets, and minimizes occupied span. Each coefficient is itself a difference between two required record starts, so its magnitude is below the span limit. Swapping either conditional's two arms preserves the set of physical words. The outer addend difference can also be taken positive by swapping the first flag, and translating the layout fixes the first occupied word at zero.

At both one-word and four-word alignment the minimum span is **200 words**, with 18 layouts after imposing those symmetries. The selected layout uses 20 eight-word packs for 152 meaningful words. No pack mixes levels. The final vector read extends the required ROM extent to **204 words**. These minima apply to the formula above and the specified field widths.

## Independent SIMD workload

Eight lanes look up arbitrary parent triples and child quadruples in an immutable, compile-time ROM. The last child-index bit uses a field of the selected parent. The two dense implementations compute the child offset directly or hoist its base so only the last bit remains on the dependent path. The product layout uses the synthesized coefficients. All arms charge emitted constant loads and broadcasts. Scratch addresses represent distinct values and every issue cycle obeys the machine engine capacities.

| Values live on entry | Original dense | Forced product | Open choice | Selected in open |
| --- | ---: | ---: | ---: | --- |
| Separate raw flags | 17 | 17 | 17 | Dense, hoisted |
| Packed four-bit prefix | 15 | 18 | 15 | Dense, hoisted |
| Parent address, parent record still to load | 13 | 13 | 13 | Dense, hoisted |
| Parent address and loaded parent record | 10 | 9 | 9 | Product |

Every cell is a proved optimum for its encoded choices. Each arm used one CP-SAT worker, seed zero and a budget of four deterministic units. Every returned schedule replayed on the local and frozen machines for three data seeds. Replay checks each lane's parent and child fields, elapsed cycles and the entire immutable memory image. Each row's receipt records its graph hashes, schedule hash, actual deterministic time and scratch extent. The warm case measures the remaining work once the cursor and parent values exist in each respective representation. Loading those values earlier carries a cost at whole-program scope.

The optional-interval model shares precedence and issue-capacity bounds with the [predicated-store study](../predicated-stores/). These bound each operation's earliest issue and required trailing cycles using the issue demand among its ancestors and descendants.

## Full benchmark

The separate physical consumer builds and later restores the table in the program. Rounds 3 and 14 share the same parent layout, and round 5 extends the address. Combined with the earlier round-9 alternative, this reduced FLOW demand from 957 to 848 at the cost of three additional pooled arithmetic lanes. It uses 52,240 arithmetic lanes, 640 above the pooled 860-cycle capacity. The whole-bundle schedule took 1,144 cycles. [Earlier comparison](https://github.com/jmalicki/anthropic-perf-eval/pull/687) · [Full producer and replay](https://github.com/jmalicki/anthropic-perf-eval/pull/690)

Fine-grained rescheduling reached 965 cycles with a certified lower bound of 901 for this fixed tape. The ordinary fixed graph proved 883. The early resource certificate requires 26 loads in 24 available slots at a 900-cycle horizon. This makes scratch assignment, true data dependencies and remaining arithmetic demand concrete targets for the next compiler experiment. The physical study uses an archived source and an explicit table producer. Automatic discovery from canonical SSA remains open. [Fixed-tape comparison and certificate](https://github.com/jmalicki/anthropic-perf-eval/pull/691)

## Reproduction

Run from the repository root with the project environment. The archived solver version is OR-Tools 9.15.6755.

```sh
uv run python -m scripts.research.product_record_layout --alignment 1 --limit 200
uv run python -m scripts.research.product_record_layout --alignment 4 --limit 200
for mode in flags packed cursor warm; do
    PYTHONPATH=. uv run python docs/research/product-record-placement/compare.py --input "$mode" --budget 4
done
uv run python -m pytest -q tests/test_product_record_layout.py
```

[Layout witnesses and solver receipts](results.json)

The [normal record-provider integration](native-stage.md) derives the linear-parent subset directly from native SSA and compares full compiler schedules.
