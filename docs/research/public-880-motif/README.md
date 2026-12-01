# A 879-cycle schedule from Sakauma’s public 880 input

Changing how eight loads select the fields of a six-word packet, then rescheduling their users, saves one scored cycle on the frozen benchmark. The source is an external instruction stream. The repository’s frontend did not emit it. Both kernels specialize to the original seven-word header and use working memory that the official grader allows them to overwrite.

| Frozen machine | Cycles | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|---:|
| External source | 880 | 10,418 | 5,239 | 1,724 | 1,591 | 843 |
| Charged address alternative before rescheduling | 881 | 10,410 | 5,241 | 1,724 | 1,575 | 843 |
| Replayed alternative | **879** | 10,446 | 5,237 | 1,724 | 1,575 | 839 |

## From two banks to one address choice

The source writes 464 fixed-address scalar defaults for 58 eight-word bank cohorts. Their destinations are contiguous. In none of the 58 are the eight source scratch addresses contiguous in the destination lane order. The last two cohorts share eight width-eight packet loads. Each packet holds two three-word alternatives. Source lanes 0 and 1 feed fixed-address defaults for banks 2054 and 2070. If bit b is set, lanes 3 and 4 overwrite those bank words. The same bit selects lane 2 or lane 5 for a third consumer. When b is clear, the conditional stores go to the dummy word at address zero.

For an eight-item group, one FMA computes all eight packet addresses as P+3b. Reloading at each shifted address makes the three selected fields available together at lanes 0, 1 and 2. For b=0 these are the original fields 0–2. For b=1 they are fields 3–5. Finite address analysis gives P in {8,14,20,26}. Even the largest shifted window ends at 36, within the allocated tree. The matcher checks every original lane use, including an extra VSELECT read whose result lane is overwritten before it is read. It also checks the two address-producing predicates and both bank ranges for intervening memory effects.

The changed program retains the sixteen fixed-address stores. It removes sixteen conditional stores and eight scalar address producers. Eight selects become copies. The witness pays for a vector constant three at tick 2 and an eight-lane address FMA after the mask at tick 847. The initial schedule gives that FMA its own bundle, making the expanded witness one cycle longer than the source. The official memory contract matters here. Removing the dummy stores can change the final contents of header word zero. No later load observes that difference. This transformation would need restoration or a private selection bank in a compiler that promises to preserve the header.

## Scheduling and validation

CP-SAT retains the original 880 as a feasible program choice. In the alternate branch, it reassigns suffix vector scratch versions, independently chooses between five pairs of XOR associations, selects scalar or vector issue for eligible operations, and schedules operations against all five engine capacities. Reloads and stores are ordered where their finite address sets can overlap. Each instruction can advance five ticks or move one tick later than its 881-cycle witness, starting at tick 840. The committed schedule chooses four XOR associations, four vector-to-scalar encodings and four scalar copies. It moves 523 of 730 suffix operations. The source-only control, with the same opening and XOR/engine choices, remains at 880. The free alternate search proved 879 optimal in this restricted model. A calendar fixed by the saved witness verifies feasibility and reproduces its exact bytes.

All nine strict upstream tests pass. Independent differential replay used seeds 0–127, with full unsigned 32-bit tree and input values for seeds 64–127. Every output agrees with the reference. Compared to the external source, 109 runs differ in final memory word zero; all other words agree in all 128 runs. The compact 879 instruction SHA-256 is `2bd6db6e218b25cc1d2297164b5ef3435af96d25a92e409dd87afceb7de84989`.

## Reproduction

Use the repository’s archived `artifacts/public-kernels/880.kernel.json`, or capture the pinned public source with `scripts/capture_public_kernel.py` as described in [the public kernel rescheduling study](../../PUBLIC_KERNEL_RESCHEDULE.md). The [Sakauma source at cb2e0554](https://github.com/Sakauma/my_original_performance_takehome/blob/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d/perf_takehome.py) has SHA-256 `c955068f8ea8c6180e4c55aea32549137228ec37364d04907370731d0431f710`. The matcher verifies the compact source instruction SHA-256 `40df13783044d0d9f41c58cf749978663383cef8e956a02171d736581c64cfb4`. The 1.9 KB timing witness contains source-relative issue deltas and choice IDs. It contains no external instruction tape.

Run from the checkout with the project Python and OR-Tools installed.

```sh
STUDY=docs/research/public-880-motif
SOURCE=artifacts/public-kernels/880.kernel.json
RESULT=artifacts/public-kernels/derived-879.kernel.json
python "$STUDY/optimize.py" "$SOURCE" "$RESULT" --packet --cut 840 --rename --assoc --window 5 --witness "$STUDY/timing.json"
sh scripts/check_upstream.sh --strict --kernel "$RESULT"
python "$STUDY/verify.py" "$SOURCE" "$RESULT"
```

Omit `--witness` for a free solve. Omit `--packet` and `--witness` for the source-only control. Free solves can select different tied calendars. The printed objective is a zero-based final issue tick. The frozen scorer supplies the returned cycle count.
