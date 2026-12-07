# How much can shallow lookups and downstream address changes save on the 888-cycle program?

At 860 cycles the machine has at most 51,600 arithmetic lanes. The banked compiler program uses 52,999. Replacing both round-5 and round-9 address producer families with free results still leaves 51,684 lanes if the shallow lookups stay. Conversely, giving all 16 recognized shallow lookups their results for free leaves 52,807 lanes with the address families unchanged. The combination leaves 51,420 lanes, a margin of **180 lanes** before paying for replacement instructions or startup and drain losses. [Native program and physical replay](https://github.com/jmalicki/anthropic-perf-eval/pull/865)

| Results supplied free to the original consumers | Arithmetic lanes remaining | Minimum cycles from arithmetic alone |
| --- | ---: | ---: |
| None | 52,999 | 884 |
| All 16 shallow lookups and root XORs | 52,807 | 881 |
| R5 and R9 addresses | 51,684 | 862 |
| Shallow results and R5 addresses | 51,932 | 866 |
| Shallow results and R9 addresses | 52,295 | 872 |
| Shallow results and both address families | 51,420 | 857 |

A second calculation asks how many of the 32 address groups must change. With all shallow results and all R9 addresses free, at least **26 R5 groups** must receive free addresses to meet the arithmetic budget. Conversely, with all shallow results and all R5 addresses free, at least **21 R9 groups** must change. These are individual necessary thresholds under the stated assumptions. Each optimum includes an independently recounted surviving instruction slice. The receipt enumerates the witness groups and both full-program scopes. [Machine-readable results](banked-opportunities.json)

## What the grants cover

The source is the banked 888 native program after complete CP-SAT assignment, fresh scratch allocation and physical replay. The lookup recognizer binds eight R3 and eight R14 groups to their physical table writers and actual consumers on both header layouts. The grant supplies the loaded words, selected children and root XOR results. It retains the original inputs at the lookup boundary. Of the other candidates, 48 groups have a different use of their child fields, and 128 have addresses outside this three-key grammar. The R5 and R9 grants remove the reaching physical producer of each of eight VLOAD base operands in each group. No round-7 group matches this address form on the banked tape.

For each combination, a backward walk from every original STORE and retained boundary input counts each surviving instruction once. Shared arithmetic stays live whenever any retained instruction consumes it. Selective grants use the same reachability and price shared ancestors once in CP-SAT. Counts retain full issued instruction widths but allow ideal pooling between ALU and VALU. They apply to transformations that preserve these roots and the other instructions' operand contracts. Changes to the stores themselves, to unrecognized consumer shapes or to arithmetic outside these regions can change that conclusion. The 857 arithmetic floor supplies no executable 857-cycle schedule.

The independently generated greedy tape and the CP-SAT-lowered tape give identical discoveries, counts and optimal group thresholds. Their serialized sources and physical tape files have different hashes.

## Why this tape now admits discovery

The original temporal lookup tracer stopped at the first conditional write. This tape has 864 such word writes, each choosing between proved fixed destinations outside the immutable input header, tree and all watched table words. The tracer now executes both possible effects symbolically through the existing temporal memory model. A conditional store's internal read of the previous word consumes no SSA read event. The observer still refuses an unbounded store, a possible watched-table alias or a conditional write to the immutable input region. Focused controls exercise retained word values, event order and refusals on both ABIs. On the archived ordinary 883 SSA (SHA-256 prefix `84b67184`), the original and updated tracers returned identical complete reports, including all 64 observed groups and 760 fixed store-word events on each layout.

From the repo root, use the lowered native output directory from [the 888 reproduction](https://github.com/jmalicki/anthropic-perf-eval/pull/865).

```sh
PYTHONPATH=.:packages/cpsat_lab uv run --locked python docs/research/ssa-gather-fields/banked_opportunities.py \
  "$run/baseline/ssa.json" "$run/baseline/kernel.json"
uv run --locked python -m pytest -q tests/test_packed_lookup_memory.py
```
