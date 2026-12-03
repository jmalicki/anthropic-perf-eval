# Paired affine hash arms on the physical 881 tape

The [pinned 881-cycle tape](881-constant-issue/README.md) contains 512 pairs with the same two affine arms, `33*x + 3925396509` and `16896*x + 2899272192`, modulo 2³². Of their XOR joins, 428 issue on VALU and 84 issue as eight scalar XORs. Each arm pair reads the same eight reaching scratch definitions. Each arm result word has exactly one reader, its corresponding XOR lane. Swapping both coefficients between the arms on odd lanes preserves the joined vector by commutativity of XOR.

The physical scan evaluates each candidate coefficient in both symbolic header layouts and requires uniform equality across all eight words. It uses per-word reaching versions to identify companion arms and scalar joins. A producer can retire only when none of its written versions have surviving readers. Three coefficient broadcasts and their three literal LOADs qualify on the pinned tape. The uniform 33 producer has other readers and stays live. The prepared 882 tape and the independently generated [cold 881 tape](881-constant-issue/native-cold-route.md) have the same census.

The fixed layout has insufficient globally unused scratch for two nine-word windows. First-fit recoloring fits the source in a 1,518-word budget and preserves all 145,996 reaching reads. Compaction after operand replacement and setup removal leaves the new windows at words 1,510–1,527. The three-row literal prologue initializes those windows with four LOADs and 14 scalar copies.

| Tape | ALU | VALU | LOAD | FLOW | STORE | Executed cycles |
|---|---:|---:|---:|---:|---:|---:|
| Pinned source | 10,505 | 5,266 | 1,651 | 856 | 95 | 881 |
| Literal-prologue witness | 10,519 | 5,263 | 1,652 | 856 | 95 | 884 |

The witness removes ten arithmetic lanes and costs one LOAD. The independent proof equates ordered memory addresses and the full memory update chain, with each benchmark header fixed and all other initial memory unconstrained. Scratch starts at zero, as on the frozen machine. Both 881 sources produce 884-cycle prologue witnesses with these issue deltas. Both witnesses pass strict frozen grading and protected-frame replay on both headers. The first transformed FMA on the original calendar issues at tick 7. The last three setup ticks have no spare ALU issues, so the removed LOAD and VALU slots alone do not provide space for the scalar constructor.

## Local startup repair

A matched startup variant synthesizes 33 from the early scalar one and twice the header rounds value. It also replaces eight adjacent, identical scalar subtractions for the separate −6 coefficient with one scalar subtraction and one broadcast. All eight original −6 results first feed the same VALU at tick 39. Moving the broadcast to the next startup tick frees seven scalar slots and costs one arithmetic lane.

With actual memory ticks and the tail fixed, a deterministic list scheduler found a proved 882-cycle witness. It retains all 1,651 LOADs and 856 FLOW issues of the source, with 10,513 ALU and 5,264 VALU issues. It saves eight arithmetic lanes, passes independent ordered equivalence and strict grading, and preserves both header frames. The sorted instruction-list digest is `3b33d5df6c3306a7eb6230a41e1779a9203fe2410086d3a01e3520e64cbca510`. Bounded list scheduling with 7-, 9-, 12- and 16-tick fixed-memory prefixes produced no 881 witness. A separate policy that moved startup reads while retaining their order also produced no 881 witness in the 7-, 10- and 15-tick windows. These are search results for the tested choices.

## Reproduction

```sh
source=docs/research/881-constant-issue/kernel.json.gz
uv run python -m scripts.research.physical_affine_windows "$source"
uv run python -m scripts.research.physical_affine_windows "$source" --out "$scratch/paired.json"
scripts/check_upstream.sh --strict --kernel "$scratch/paired.json"
uv run python -m scripts.memory_contract_report --kernel "$scratch/paired.json" \
    --contract frame-preserving --layouts all --enforce
```
