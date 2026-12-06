# Why the full packet programs still need a change to the computation

An 860-cycle schedule gives the scalar and vector arithmetic engines 51,600 lane slots. The two-anchor program has **51,588 distinct mandatory arithmetic results** after lane-wise common-subexpression elimination, constant folding, free broadcasts, and allowing immediate additions to run on FLOW. The total appears to fit. Following the operands from input loads to stores places **51,569** of those results in ticks **[3,859)**. That window has **51,360** slots. At least 209 results must leave the window, cease to require arithmetic, or disappear. Reordering the same expression graph cannot achieve that.

The same measurement on two executed paths of the fast public program leaves **139 slots free** in the corresponding window. Its frozen-ABI replay returned the expected Values at 861 cycles for both seeds. This comparison points to program transformations that change how loads get their addresses. [Compiler programs and physical validation](../interleaved-pooled-retiming/README.md) · [Public program provenance and ABI](../public-kernels/README.md)

| Program | Physical cycles | Mandatory arithmetic in [3,859) | Excess at 860 | Lower bound on normalized expressions |
| --- | ---: | ---: | ---: | ---: |
| Ordinary compiler | 883 | 52,160 | 800 | 874 |
| Interleaved, joint | 887 | 51,698 | 338 | 866 |
| Interleaved, rebound | 885 | 51,698 | 338 | 866 |
| Two anchors in 16 groups | 887 | 51,569 | 209 | 864 |
| Public reference, each observed path | 861 | 51,221 | −139 | 858 |

There are 17,792 mandatory multiply-add lane results in the two-anchor window and 17,369 in the reference. Other operators offset 75 of that 423-result difference. Both programs have 8,192 right shifts in the window. In the two-anchor program a multiply-add directly supplies the address of 1,280 VLOADs, and a prior load supplies two. On each reference path the corresponding counts are 739 and 263. These counts include setup and use actual reaching word definitions. A reference LOAD can read a value staged by an earlier STORE. Replacing an address calculation this way requires the compiler to price the upstream producer, any additional loads, the lifetime of the staged data, and every later user of the coordinate. The reference also has 256 scalar LOADs whose addresses come from a multiply-add. A difference in VLOAD counts alone cannot price a replacement. [Compiler counts](compiler.json) · [Reference counts](reference.json)

## What the bound covers

The checker interprets each validated straight-line issue at word granularity. Reads observe the scratch snapshot before bundle writes. Each memory-read lane introduces a fresh value dependent on its address. Every stored word and store base is an output. Dead values disappear. Memory may be reordered, scratch is unlimited, constants and broadcasts are free, and all lanes may be repacked for free. For the external comparison the frozen simulator executes the original guarded program first. The checker then grants free control transfers on that executed path. Both seeds happen to give identical counts. The reference result covers those traces under the reference's seven-word header.

Pure terms share one definition across instructions and lanes. The normalizer folds constant words, commutative operands, identity and absorbing elements, equal select arms, constant predicates, unit-coefficient multiply-adds and repeated immediate displacements modulo 2³². A term with two input constants in a multiply-add may precompute the product. All other multiply-adds keep their ternary operator. Each distinct remaining scalar arithmetic result costs one pooled lane. Each distinct base plus a constant may instead use one scalar FLOW add. Up to eight distinct selected lane results may share a FLOW issue, regardless of their original placement.

These bounds apply to schedules realizing these normalized expression graphs, with the original memory-read values and store roots. Semantic alternatives such as changing a table payload, sharing a value across two memory reads, implementing a select with a different circuit, or fusing two ordinary operations into a new multiply-add need their own accounting. Directly imposing a physical tape's floor on an optimizer offering such choices would exclude valid schedules.

For a result with head at least `h` and tail at least `t`, the issue window in an `H`-cycle schedule is `[h,H−t)`. A consumer issues at least one tick after its input, and a final store takes one tick after its last input. The checker tests all head and tail thresholds. Let `A` count mandatory arithmetic terms in the window, `F` count flexible immediate adds, and `S` count distinct select lanes. With `L = H−h−t`, the resulting necessary inequalities are

```text
A ≤ 60L
ceil(S/8) ≤ L
A + F + ceil(S/8) ≤ 61L
```

The coupled inequality follows by summing both port capacities. The third row charges each flexible add once whichever port handles it. The lane and port counts deliberately grant scalar arithmetic the full pooled throughput. [Normalizer and window calculation](semantic_floor.py)

## Stronger floors for retiming the emitted instructions

Holding the actual instructions and reaching scratch producers fixed yields stronger certificates. These checks release scratch reuse and all memory ordering. Eligible vector binary lanes may issue independently, original scalar arithmetic may use the whole arithmetic pool, and every issue has the full horizon available. Original vector multiply-adds and broadcasts stay intact. The verifier reconstructs each graph from the published tape and computes its minimum priced demand with integer arithmetic.

| Physical program | Excluded horizon | Minimum priced demand | Priced capacity | Lower bound | Physically replayed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Interleaved, rebound | 874 | 104,398 | 104,390 | **875** | 885 |
| Two anchors in 16 groups | 872 | 4,271,154 | 4,270,714 | **873** | 887 |

Price discovery used GLOP with a 12-unit deterministic budget per horizon and six leading and three trailing single-tick buckets. At the next horizon each bucket relaxation attained zero excess, which leaves feasibility open. Verification of the saved prices needs no numerical solver. The earlier 880 bound for a particular scratch placement has a different scope. [Rebound prices](rebound-price.json) · [Two-anchor prices](dual16-price.json) · [Exact results](prices.json)

## Reproduction

Run these commands from the repository root. The external reference remains in the repository's local cache. Only aggregate reference measurements are distributed. The small check compares word-normalization results to 32-bit Z3 expressions and independently solves a two-port scheduling example with one CP-SAT worker and a one-unit deterministic budget. The analytical bound and proven optimum for the example are both six ticks.

```sh
study=docs/research/packet-recoding-proof
export PYTHONPATH=.
python "$study/check.py"
python "$study/semantic_floor.py" docs/research/interleaved-pooled-retiming/*-[0-9][0-9][0-9].json.gz | diff "$study/compiler.json" -
python "$study/prices.py" | diff "$study/prices.json" -
python "$study/reference.py" artifacts/public-kernels/861.kernel.json | diff "$study/reference.json" -
```
