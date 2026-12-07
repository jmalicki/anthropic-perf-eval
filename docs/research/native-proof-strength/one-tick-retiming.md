# A one-tick native retiming obstruction and a global FLOW lag

The replayed [883-cycle S905 schedule](../native-middle-shifts/README.md) cannot reach 882 if each active issue either stays at its donor date or advances one tick and its original mode remains fixed. The static proof uses no lane orders and allows auxiliary clock dates to move freely. It finds a VALU overload at tick 861. The same analysis identifies a separate unconditional cut, `makespan ≥ c11002 + 21`, that holds with every date and mode free. [Source and derivation receipt](one-tick-retiming-receipt.json)

## One-tick neighborhood

For each engine and donor tick `t`, let `A[t]` count issues from that tick that advance. The exact issue load at `t` is the donor load minus `A[t]` plus `A[t+1]`. Every tight source arc `x ≥ y + lag` implies that if `x` advances then `y` advances. For an auxiliary clock, advance means any date at least one tick earlier. Its date need not advance by exactly one tick. Variable domains provide the initial non-advance facts, and the 882 cap forces makespan to advance.

The second propagation pass forces c11002 to move from 862 to 861 and leaves six occupants at 861. Those occupants are c11186, c11187, c11223, c11093, c11094, and c11282. Seven issues exceed the six-slot VALU capacity. The contradiction uses only necessary source constraints, so it also excludes schedules that would need additional scratch or completion checks within this neighborhood. It leaves the unrestricted 882-cycle decision open.

Tracing only the reasons used by the overload leaves 1,577 original guard values and one-sided bounds on 3,122 active issue dates as sufficient assumptions. None of the eight switches used to construct S912 is among those guards, and the verified S912 donor gives the same proof as S905. Among the 20 candidate switches that preserve the incumbent operation dates, the original certificate uses only `shift_11930 = 0`. The aggregate shift count is free.

## Unrestricted FLOW cut

The source contains two mandatory one-tick FLOW intervals at c11633 and c11638. Four unconditional original precedence paths give each a release of at least `c11002 + 9` and a deadline of at most `makespan − 11`. FLOW capacity one requires two distinct integer ticks in that interval. Therefore `makespan − c11002 ≥ 21`. The strongest raw unconditional linear path without this resource argument gives only 20.

The proof places no restrictions on issue orders, mode values, or displacements. The exporter adds one original-variable linear constraint and keeps the original objective. The complete S905 assignment replays on the original and augmented source. With only the 882 cap imposed, signed-difference hull propagation lowers the latest date of c11002 from 862 to 861 and tightens upper bounds on 1,912 original potential issue clocks. These are static hull changes.

Using the certified lag in the neighborhood proof reproduces the tick-861 overload with none of the 20 candidate mode switches fixed. This derivation needs 1,573 other guard values and one-sided bounds on 3,120 active issue dates. It allows arbitrary displacements on all other issue clocks and leaves the aggregate shift count free.

## Reproduce

From the repository root in the project's OR-Tools environment:

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/one_tick_retiming.py" \
  | diff - "$study/one-tick-retiming-receipt.json"
```

The checker runs without a solver. Pass `--export` with an unused output path to write the uncapped original-objective proto with the single FLOW row.
