# Overlapping stores for a packet continuation

The public 861 tape uses two shifted views of a D5 packet to send its next address straight to memory. It uses the round-5 bit to choose a **one-word** destination shift. The round-6 bit instead chooses whether a second view overwrites that destination. The two bits never combine into a four-position store displacement.

Let `x` and `y` be the low bits of the lazy hashes at rounds 5 and 6. They are the complements of the true path bits because the deferred XOR constant is odd. Let `H` be the item’s bank word. The even bank positions use full eight-word stores. Stores at the odd positions repair the words that wide writes can overlap. The table gives the source field in the same item's D5 load and the cases in which the store writes its bank rather than a sink.

| Cut | Position | Source fields starting at | Active destination | Writes to bank when |
| --- | --- | --- | --- | --- |
| D6 | Even | 0 | `H + x − 1` | Always |
| D6 | Odd | 1 | `H` | Always |
| D6 | Odd | 0 | `H` | `x = 1` |
| R7 | Even | 3 | `H + x − 1` | Always |
| R7 | Even | 5 | `H + x − 1` | `y = 1` |
| R7 | Odd | 4 | `H` | Always |
| R7 | Odd | 3 | `H` | `x = 1` |
| R7 | Odd | 6 | `H` | `y = 1` |
| R7 | Odd | 5 | `H` | `x = 1` and `y = 1` |

Field numbers denote exact reaching scratch versions, including payloads that have already been partially overwritten by the time a later view is written. Only the named useful source lanes need to survive. The two banks occupy sixteen distinct words under the frozen header. The disabled-store footprints never touch either bank. The D6 reload reads field `1 − x` for each item. The R7 reload reads its complete continuation pointer from field `4 − x + 2y`.

The first transfer of control is at PC 772. Every D6 reload is at PC 91–651 and every R7 reload is at PC 116–675, on the fixed instruction prefix. The proof names the port and item from each seeded reference trace, then checks physical def/use identities and structurally matches all 512 bit producers to the 32-bit lazy hash expression. It treats each branch independently when walking guarded stores backwards from every reload word. It includes any stores that can alias under abstract finite address values and checks that the last writer always supplies the correct scratch version. This succeeds for all 512 read words even if bits of different items can vary independently. The claim concerns the pinned frozen tape and its fixed prefix. It does not assume that the later PCs or memory frame match the second ABI.

There are 1,152 distinct STORE issues in these routes. Four constructed complete input profiles on one fixed tree realize all four local bit pairs at every item and exercise each physical store's entire address set. These witnesses establish exact local destinations without using sample frequencies as a proof of cross-item independence. The per-slot map can be regenerated with `--details`.

The original compressed calendar relies on the vendored simulator's within-bundle write priority as well as inter-bundle order. The load sees pre-bundle RAM. A colliding STORE later in the same slot list replaces the earlier pending word. Reversing this priority invalidates 241 read words in the independent-bit proof. Reversing one colliding STORE pair changes an observed bank word on a constructed input. The checker derives the colliding pair and read from the failed last-writer proof. The original tape gives the correct final values for all four constructed profiles.

## Compare with the 912 two-bank producer

| Runtime cut | Public 861 | Two-bank 912 |
| --- | ---: | ---: |
| D6 child selection or transport | 128 VSTORE, 256 STORE, 32 VLOAD, 32 address VSELECT | 64 VSELECTs directly selecting D5 fields 0 and 1 |
| R7 bank writes | 256 VSTORE and 512 STORE | 256 STORE from D5 field 3 |
| R7 bank reloads | 32 VLOAD | 32 VLOAD |
| R7 cursor formation | 64 address VSELECTs using the D6 alignment result, zero arithmetic lanes | 64 FMAs, 512 arithmetic lanes |

The 912 tape issues 10,515 ALU, 5,212 VALU, 1,697 LOAD, 875 FLOW and 372 STORE in total. Simply substituting the public R7 transport would add 512 STORE issues and 64 FLOW issues if the D6 alignment result is already supplied. Otherwise that alignment also needs to be formed. Four continuation pointers require three additional live words in each of 32 static D5 records. The D6 child route, the larger stage footprint, the sink leases, the wide store calendar and the downstream R9 consumer all need their own accounting. [Two-bank producer and composed tape](https://github.com/jmalicki/anthropic-perf-eval/pull/820)

A compiler alternative can treat a short-lived bank as a guarded projection from packet fields. Split the predicate across a one-word alignment and a choice of contiguous source view, then prove the last writer for each demanded bank word, including any scalar repair. The memory model needs a write-order edge for each noncommuting overlap. Use explicit slot priority only when the backend models it. Otherwise give the writes a strict positive time separation. Keep the single-base continuation and its arithmetic as a competing alternative. The certificate describes the semantic transformation and its conditions from a fixed executable. It does not install the public instruction sequence in the compiler.

## Reproduce

Set `public` to the original frozen 861 archive and `two_bank` to the 912 tape reproduced from the linked study. Use the project Python from the repository root. The runner checks both instruction digests before replay. The optional map lists physical store positions, exact source versions, condition cones and all four local destinations.

```sh
out=$(mktemp -d)
study=docs/research/record-continuation-choice
PYTHONPATH=. python "$study/shifted_stores.py" "$public" 123 --two-bank "$two_bank" --details "$out/stores.json"
PYTHONPATH=. python "$study/shifted_stores.py" "$public" 9241 --two-bank "$two_bank"
```
