# Paired affine hash arms on the physical 881 tape

The [pinned 881-cycle tape](881-constant-issue/README.md) contains 512 pairs with the same two affine arms, `33*x + 3925396509` and `16896*x + 2899272192`, modulo 2³². Of their XOR joins, 428 issue on VALU and 84 issue as eight scalar XORs. Each arm pair reads the same eight reaching scratch definitions. Each arm result word has exactly one reader, its corresponding XOR lane. Swapping both coefficients between the arms on odd lanes preserves the joined vector by commutativity of XOR.

The physical scan validates the complete tree shape before evaluating each candidate coefficient under both headers. It requires uniform equality across all eight words. It uses per-word reaching versions to identify companion arms and scalar joins. A producer can retire only when none of its written versions have surviving readers. Three coefficient broadcasts and their three literal LOADs qualify on the pinned tape. The uniform 33 producer has other readers and stays live. The prepared 882 tape and the independently generated [cold 881 tape](881-constant-issue/native-cold-route.md) have the same census.

The fixed layout has insufficient globally unused scratch for two nine-word windows. First-fit recoloring fits the source in a 1,518-word budget and preserves all 145,996 reaching reads. Compaction after operand replacement and setup removal leaves the new windows at words 1,510–1,527. The three-row literal prologue initializes those windows with four LOADs and 14 scalar copies.

| Tape | ALU | VALU | LOAD | FLOW | STORE | Executed cycles |
|---|---:|---:|---:|---:|---:|---:|
| Pinned source | 10,505 | 5,266 | 1,651 | 856 | 95 | 881 |
| Literal-prologue witness | 10,519 | 5,263 | 1,652 | 856 | 95 | 884 |

The witness removes ten arithmetic lanes and costs one LOAD. The independent proof equates ordered memory addresses and the full memory update chain, with each benchmark header fixed and all other initial memory unconstrained. Scratch starts at zero, as on the frozen machine. Both 881 sources produce 884-cycle prologue witnesses with these issue deltas. Both witnesses pass strict frozen grading and protected-frame replay on both headers. The first transformed FMA on the original calendar issues at tick 7. The last three setup ticks have no spare ALU issues, so the removed LOAD and VALU slots alone do not provide space for the scalar constructor.

## Local startup repair

A matched startup variant synthesizes 33 from the early scalar one and twice the header rounds value. It also replaces eight adjacent, identical scalar subtractions for the separate −6 coefficient with one scalar subtraction and one broadcast. All eight original −6 results first feed the same VALU at tick 39. Moving the broadcast to the next startup tick frees seven scalar slots and costs one arithmetic lane.

With actual memory ticks and the tail fixed, a deterministic list scheduler found a proved 882-cycle witness. It retains all 1,651 LOADs and 856 FLOW issues of the source, with 10,513 ALU and 5,264 VALU issues. It saves eight arithmetic lanes, passes independent ordered equivalence and strict grading, and preserves both header frames. The sorted instruction-list digest is `3b33d5df6c3306a7eb6230a41e1779a9203fe2410086d3a01e3520e64cbca510`. Bounded list scheduling with 7-, 9-, 12- and 16-tick fixed-memory prefixes produced no 881 witness. A separate policy that moved startup reads while retaining their order also produced no 881 witness in the 7-, 10- and 15-tick windows. These are search results for the tested choices.

At the seven-tick boundary, exact one-worker CP-SAT held actual memory issues at their original relative ticks and left the tail fixed. It allowed the three coefficient LOADs to move, synthesized 33 on ALU, and allowed a scalar copy to occupy ALU or FLOW. All six solves completed within a configured budget of one deterministic unit apiece.

| Local constructor | 881 result | Consumed deterministic units | 882 result | Consumed deterministic units |
|---|---|---:|---|---:|
| Scalar copies | INFEASIBLE | 0.006302244 | Proved witness | 0.016090738 |
| Scalar copies with the separate −6 broadcast | INFEASIBLE | 0.005289898 | Proved witness | 0.012604954 |
| One addend broadcast and five scalar patches | INFEASIBLE | 0.001878568 | Proved witness | 0.219455979 |

All three 882 calendars passed the ordered physical proof on both headers. These infeasibility results apply to the stated local startup models and fixed tail. With scalar-use forwarding and a fixed-memory ten-tick prefix, CP-SAT proved 881 infeasible at 0.013395798 deterministic units and found a verified 882 at 0.037219193. A 16-tick model that may move main-memory reads while preserving their order stopped at 1.000293920 deterministic units with 881 unresolved.

## Testing the inherited 880-cycle price

The optional scalar-use forwarding step finds the single surviving consumer of the uniform 33 VALU FMA. It reads only lane zero, so the transform redirects it to the already-constructed stripe word and retires the whole vector producer. The literal-prologue version then saves 18 arithmetic lanes. Applying the forwarding to the 882 startup witness saves 16 lanes, with LOAD and FLOW unchanged.

| Physical graph | Arithmetic-lane delta vs. pinned 881 | FLOW delta | H880 priced work | H880 verdict |
|---|---:|---:|---:|---|
| Pinned 881 | 0 | 0 | 52,583 | Excluded |
| 882, FLOW-neutral startup | −8 | 0 | 52,573 | Excluded |
| 882, FLOW-neutral startup with scalar forwarding | −16 | 0 | 52,573 | Excluded |
| 882, two scalar copies issued on FLOW | −10 | +2 | 52,571 | Inconclusive |
| 882, ten-tick startup with forwarding and two FLOW copies | −18 | +2 | 52,571 | Inconclusive |

Each price check lifts the corresponding physical graph under both headers with synchronous shifts and prices it against capacity 52,572. The FMA removed by forwarding could already issue before the price starts charging arithmetic, so its lane saving does not lower the weighted minimum. The two-FLOW variant lowers that minimum below capacity. Conditional testing of the same price proves 89 of 148 tested clock cutoffs, tightens 421 physical operation domains, and fixes 13 clocks without contradiction.

Four other compatible archived prices independently exclude 880 on the two-FLOW graph. The [mixed-port exchange price](mixed-port-881/target-880-after-exchange.json) gives 52,607 against 52,600 capacity. The [guided joint-packet price](joint-packet-bias/guided-target880.json), [mixed-port inverse price](mixed-port-881/inverse-target-880.json), and [shadow scratch price](shadow-scratch/gap3-target880.json) also give positive deficits in their own units. On the ten-tick forwarding witness, the exchange price is inconclusive by one unit, while the other three still exclude 880. All four altered 882 calendars pass ordered proof, strict frozen grading and both frames. The H880 exclusions address fixed scratch-version dependencies under synchronous VALU shifts.

## Packed literal-port source

The packed 881 result of [the literal-port rewrite](https://github.com/jmalicki/anthropic-perf-eval/pull/491), instruction digest `490003c5b9a06c36f0c9ca9dd3e2f152fe778cf93a695a5a2d46b060c8eb40fb`, has the same 512 pairs and three private broadcast/LOAD pairs. Scalar forwarding retires the same uniform 33 FMA. The prologue witness checks 146,023 recolored reaching reads, saves 18 arithmetic lanes, and adds one LOAD. It grades at 884 cycles, preserves both frames and passes the ordered memory proof on both headers.

All six archived prices are inconclusive on the packed affine graph. The inherited constant-issue price is 39 units under capacity, and the mixed-port exchange price is 28 under. The joint-packet full and guided prices are 32,392 and 1,211 under, the mixed-port inverse is 1,247 under, and the shadow-scratch price is 11,456 under. Each deficit is in the corresponding price's units.

| Packed local startup model | 881 result | Consumed deterministic units | 882 result | Consumed deterministic units |
|---|---|---:|---|---:|
| Seven ticks, fixed memory issues | INFEASIBLE | 0.008373994 | Proved witness | 0.020825470 |
| Ten ticks, fixed memory issues, 16896 synthesized as `33 << 9` | INFEASIBLE | 0.144757834 | Proved witness | 0.041502746 |
| Ten ticks, memory reads may move in order | INFEASIBLE | 0.181937446 | Proved witness | 0.106908699 |

Each model retains the tail. The scalar 882 witness saves 18 arithmetic lanes and trades one scalar copy to FLOW, with LOAD unchanged. The shift-synthesis 882 witness saves 17 lanes and one LOAD while adding one FLOW issue. Both preserve the ordered memory effects on both headers and pass strict frozen grading.

A source postpass receipt stays in the report as parent provenance. The witness carries the new instructions and the report records their own digest.

## Reproduction

```sh
source=docs/research/881-constant-issue/kernel.json.gz
uv run python -m scripts.research.physical_affine_windows "$source"
uv run python -m scripts.research.physical_affine_windows "$source" --out "$scratch/paired.json"
scripts/check_upstream.sh --strict --kernel "$scratch/paired.json"
# Add --forward-scalar-users to the materialization command to verify the shared-33 retirement.
uv run python -m scripts.memory_contract_report --kernel "$scratch/paired.json" \
    --contract frame-preserving --layouts all --enforce
```
