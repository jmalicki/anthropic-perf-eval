# A restored bank for a shared carry

The opt-in `packet-grandchild-bank` transform also recognizes a vector assembled from eight matching scalar select trees. The input leaves must come from four distinct fields of one packet VLOAD per lane. The predicates must come from the matching lanes of two vectors, and the result must feed both scalar gather addresses and vector subtraction. The transform replaces the assembled vector with a contiguous VLOAD into the same SSA group, so both consumers use the same reaching words.

Each lane writes the default into the bank and then writes three overrides. Three VSELECTs direct the overrides either to that lane's bank word or to its sink word. The memory dependency pass preserves the default, first, second, both, and reload order at each lane. The native bounded lease check requires a covering original restore for both eight-word windows and proves disjointness from any intervening access. It accepts proven scalar lanes of the existing header VLOAD as array bases. The bounded lease requires a segment without pauses or potentially faulting division. It authenticates selectable scalar constants and requires vector constants to use their ordinary broadcast encoding or a fixed instruction before trusting addresses.

## Independent compiler input

The fixture writes the eight source packets from the runtime Tree pointer. A preceding read and write of the first bank window produce one predicate. The old sink is loaded separately, and the original source contains covering restores. Both arms retain the packet writes and restores. No tail is read or written for the temporary bank or sink beyond its eight words. The fixture checks all predicate pairs, both header layouts, and three memory initializations per layout. It compares the complete final memory and checks that the forced arm's eight gather addresses and vector subtraction read the same reload.

The original and forced graphs were solved with one worker, seed 0, fixed constant LOAD encodings, static makespan rows, no hint-domain clipping, and a budget of 16 deterministic units per arm.

| Arm | Cycles | Proven lower bound | LOAD | STORE | FLOW | ALU | VALU | Peak scratch words |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Original | 52 | 52 | 36 | 13 | 44 | 2 | 7 | 93 |
| Forced bank | 45 | 45 | 40 | 45 | 23 | 19 | 7 | 127 |
| Open pair of graphs | 45 | 45 | 40 | 45 | 23 | 19 | 7 | 127 |

The open result takes the minimum of the two native incumbents and the minimum of their lower bounds. Both graphs were physically lowered and replayed, and the selected open result was replayed again. The result certifies the two graphs under the fixed encoding policy. Open uses the sum of the two solve budgets consumed. The production transform is selected explicitly through the existing pass switch.

```sh
./scripts/test.sh rust-shallow -- bank --nocapture
./scripts/test.sh rust-shallow -- native_restored_scalar_bank_exact_portfolio --ignored --nocapture --test-threads=1
```

## Full compiler controls

The full driver compiles the 883-cycle plan and the same plan configured with a four-field stored successor. Each control uses the ordinary compiler entry point, the graded memory contract, and a common pass chain with the bank limit set to zero or one. Both settings produced bit-identical tapes at 883 for the original plan and at 910 for the four-field plan. Each was replayed on both header layouts and passed machine-to-SSA checking.

The original plan contains no matching four-way select. The four-field plan has 32 matching vector selections and zero supported leases. The first refusal is an R5 VLOAD whose decomposed relative-record address comes from an FMA with a SelectChoice bias and an OR of a hash-derived value as scale. The range annotation covers starts in input storage `[0,274)` and a width of eight. The bounded lease checker cannot derive a physical footprint from those producers, so this annotation cannot justify a bank or sink lease.

```sh
uv run python docs/research/scalar-carry-bank/full.py "$STUDY_DIR/base"
uv run python docs/research/scalar-carry-bank/full.py "$STUDY_DIR/base-enabled" --force
uv run python docs/research/scalar-carry-bank/full.py "$STUDY_DIR/four" --four
uv run python docs/research/scalar-carry-bank/full.py "$STUDY_DIR/four-enabled" --four --force
```

The follow-up proves these address ranges from the actual SSA, preserves scratch fields across overlapping packet loads, and measures the full 910/911 comparison. [Full physical bank and lower bounds](full-footprints.md)

## Preference under store demand

The independent fixture also has a mode that writes 96 additional rows to disjoint Values words. Row `r` contains the eight input seed words plus `r` modulo 2³². Four interleaved address and value recurrences supply the rows from the runtime Values pointer. The replay checks all 768 new output words, both original outputs, and the complete remaining memory. Both arms run the same row generator and retain the original covers for the bank and sink.

Both arms use one worker, seed 0, fixed constant LOAD encodings, static makespan rows, and a 16-unit deterministic budget per arm. The scheduler sizes each horizon from its complete greedy hint, uses the default LP and reduced-cost subsolvers, and leaves per-operation ALAP clipping disabled.

| Arm | Optimum | LOAD | STORE | FLOW | ALU | VALU | Peak scratch words | Deterministic units |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Original | 58 | 39 | 109 | 48 | 94 | 105 | 527 | 9.374182 |
| Forced bank | 74 | 41 | 141 | 27 | 111 | 105 | 441 | 14.850346 |
| Open pair of graphs | 58 | 39 | 109 | 48 | 94 | 105 | 527 | 24.224528 |

Both native optima were lowered and replayed on both header layouts and three input initializations. The open portfolio selected the original and replayed it again. The bank's 141 stores alone require at least 71 cycles on two store ports, already above the original's physically replayed 58 cycles. The native model additionally prices address and data readiness and closes the bank at 74.

```sh
./scripts/test.sh rust-shallow -- native_scalar_bank_replays_observed_store_pressure --nocapture
./scripts/test.sh rust-shallow -- native_scalar_bank_store_pressure_exact_portfolio --ignored --nocapture --test-threads=1
```
