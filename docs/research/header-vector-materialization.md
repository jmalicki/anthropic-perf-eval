# Computing scalar setup from the loaded benchmark header

The prologue can use spare VALU slots immediately after the header load to compute several different scalar values in one instruction. Later instructions can read individual lanes directly. A scalar ALU slot can likewise compute an address whose value differs between the seven- and eight-word headers.

The pass interprets both layouts symbolically. For each scalar definition it records both values, every reader, and the last read. It enumerates operations on the scratch words available at tick 1 and checks scratch lifetimes, including reads on the cycle of the first overwrite. At most one destination per free issue slot is selected from disjoint scratch banks, preferring banks with the latest first overwrite. This destination selection limits the search. Rewriting independently compares the symbolic values of every surviving operand before issue and checks the final memory footprint under both layouts.

CP-SAT chooses which definitions to replace. Recipes that cover the same definitions share a Boolean variable. Distinct chosen recipes need distinct eligible scratch banks. Hall's condition enforces that requirement on each union of eligible banks, and a matching recovers concrete destinations after solving. This projection is exact for the enumerated offers. The objective first maximizes definitions retired inside the requested issue windows, then minimizes added instructions, then maximizes total definitions retired.

## Full-size experiment

Both stages used a budget of one deterministic unit. The vector search considered 32 placements with 16 distinct sets of replaceable definitions. It proved its local optimum in 0.00008114 deterministic units. The scalar search considered 72 placements with nine distinct sets and proved its local optimum in 0.00000465 units.

| Stage | Physical input → output (instruction digest prefix) | Change at tick 1 | Issues retired at their original clocks |
| --- | --- | --- | --- |
| Mixed vector | `312d46a7` → `ab138af9` | Two VALU right shifts | ALU at 1 and 15, FLOW at 9, LOAD at 19 |
| Mixed scalar | `343392ed` → `91a10e39` | Four scalar ALUs | ALU at 22, 26, 30 and 48 |

One vector supplies 8, 128 and 5 from different lanes. Clearing the FLOW slot at 9 and ALU slot at 15 then permits a separate compiler pass to recover a VSELECT and relocate FLOW issues. That pass converts the first output into the second input. [Input generation](https://github.com/jmalicki/anthropic-perf-eval/pull/459) and [VSELECT recovery](https://github.com/jmalicki/anthropic-perf-eval/pull/461).

The four scalar operations produce addresses 262, 2062, 2070 and 2294 on the seven-word header, each one greater on the eight-word header. These changes retain the 881-cycle schedule. On the second input an exact weighted-capacity certificate excluded 880 on the lifted fixed graph. After the four replacements the same 12-head/8-tail endpoint LP found zero capacity violation at 880. A cold CP-SAT search on the new graph spent 100.002991 deterministic units across 203 windows without producing an 880-cycle calendar. Whether the new graph can reach 880 remains open.

Run the following with the physical input tapes from the two linked experiments. The commands print the selected instructions, retired clocks, solver status, consumed deterministic time and instruction digests.

```sh
uv run python -m scripts.research.header_vector_materialization "$STARTUP_TAPE" \
  --prefer flow 9 10 --prefer alu 15 16 --out mixed-vector.json
uv run python -m scripts.research.header_vector_materialization "$RECOVERED_SELECT_TAPE" \
  --engine alu --prefer alu 2 877 --out mixed-scalar.json
```
