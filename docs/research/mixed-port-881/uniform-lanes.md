# Choosing when to issue individual lanes of a uniform vector

The compiler searches every uniform VALU result on the two concrete benchmark headers. It admits known scalar arithmetic and shift expressions for the target value, using live registers outside the destination bank. Every replacement writes the original physical output word. Its issue window starts after the previous write and all reads of the old value, and finishes before the next write and the first reader of the original result. An originally empty, unexecuted bundle cannot receive a new instruction.

The CP-SAT model can keep the complete original or replace one vector instruction. A selected vector requires one scheduled issue for each of its eight result words. It charges each scalar against the issue prices at its own clock, observes spare ALU capacity and charges the retired VALU under the certificate's issue projection. The primary objective maximizes saved issue price. The secondary objective schedules earlier clocks first with greater weight on the lower lane numbers. The candidate grammar keeps one proved expression per clock and vector value. Clocks with identical available lane masks and unit price are interchangeable for feasibility. The search retains the earliest clocks in each such class until their capacity covers the entire mask.

An earlier constant-synthesis pass requires dead setup savings greater than a vector and uses a common placement window. This pass prices equal-work rewrites and each word's own window. It therefore admits a single eight-lane vector being exchanged for eight ALUs spread across partially occupied clocks. The physical checker compares every load address as well as both final memories and write footprints. [Earlier constant synthesis](../../../scripts/research/constant_splat_calendar.py)

## Measured complete tapes

Starting from the inverse-affine tape with instruction digest `343392ed229cb393d09aa919f527cd1b21357970099e05084777e88a035973f2`, eight free ALUs at tick 1 can build the eight words of vector 4 before its original tick-2 vector addition. The control program has only four free ALUs at tick 1 after the compiler hoists four other scalar results. Its instruction digest is `91a10e39293b4acb1d316d52779723e6e232c846e9c69837196f05d73103d085`. Four scalar shifts produce 4 at tick 1, then four scalar subtractions produce the remaining words at tick 2. This frees the tick-2 VALU slot. Both outputs still execute 881 cycles in the strict frozen test and both complete interpreter layouts on seeds 123 and 9241. The store footprint covers exactly 256 index words and 256 value words in each replay.

| Parent | Arithmetic lanes moved before tick 2 | Result instruction digest |
|---|---:|---|
| Inverse affine | 8 | `5310b240ab5e221d812ba7172e8618024354d1ab9518f2dbbe3dc879ad6c809a` |
| Four scalar results already hoisted | 4 | `34f438dd33fc6c230c071a7ceac29ad3bf03bbe03cfc1133591fb6f1936765fa` |

On both changed graphs, unrestricted 12-head/8-tail price discovery with an 8-unit deterministic budget reached LP optimality with zero pooled slack and returned no verified H880 separator. The calendar search on the eight-lane first row consumed 90.000028 deterministic units over 174 windows without a full 880 schedule. On the four-lane combined row it consumed 90.000066 deterministic units over 195 windows, also without an encoding attempt. [Inverse-affine source](https://github.com/jmalicki/anthropic-perf-eval/pull/461)

The generic CP-SAT pass reproduced both digests from the complete input tapes. Each solve admitted eight candidate vector packages and retained the unchanged choice. The synchronous row reached OPTIMAL in 0.000433 deterministic units and saved 344 price units. The partially asynchronous row reached OPTIMAL in 0.002453 deterministic units and saved 172. Both use the factor-43 arithmetic price from the inverse-affine graph. These are optimal substitution choices within the enumerated offers and fixed external clocks.

## Replay

Supply a source tape from either row, the [source graph's price certificate](https://github.com/jmalicki/anthropic-perf-eval/blob/study/inverse-affine-flow/docs/research/mixed-port-881/inverse-target-880.json), and a new output path.

```sh
uv run python scripts/build_slot.py run --slot S --who priced-lanes --purpose "choose word issue clocks" --minutes 2 -- \
  uv run python -m scripts.research.priced_uniform_lanes "$source" "$price" --out /tmp/uniform-lanes-881.json
sh scripts/check_upstream.sh --strict --kernel /tmp/uniform-lanes-881.json
```
