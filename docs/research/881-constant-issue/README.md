# An 881-cycle physical calendar

The height-10, batch-256, 16-round kernel runs in **881 cycles**. The vendored frozen grader passed correctness and all eight speed thresholds. The reconstructed output has the same final memory and the same 512 written words as the [pinned 882-cycle tape](../882-affine-flow/README.md) for both benchmark headers. The native reserve compiler and the post-scheduling repair are separate measurement paths.

| Tape | Cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Earlier 882 witness | 882 | 10,489 | 5,269 | 1,654 | 860 | 95 |
| Prepared source | 882 | 10,488 | 5,268 | 1,652 | 856 | 95 |
| Recovered calendar | **881** | 10,505 | 5,266 | 1,651 | 856 | 95 |

## Obtaining the calendar

[Cold preparation](cold-preparation.md) reconstructs the prepared source from the pinned 882 tape using the generic setup and operand-sharing passes.

The preparation starts from the earlier 882 witness. Eight scalar subtractions form the vector constant −6 in spare startup ALU slots using header values 10 and 16. The arithmetic vector holding 16 can itself be obtained by broadcasting the live rounds word in cycle 1. Another constant broadcast can move from cycle 3 to cycle 2. At each operand use, matching equal registers across both layouts and keeping their reaching producers eliminates four FLOW immediates, two constant loads and one scalar addition. The complete [prepared source](prepared-source.json.gz) is included because physical operation IDs depend on this instruction list and its order.

One-tick dependency-closed contractions supplied candidate calendars. A sequence of local CP-SAT repairs at the head minimized remaining machine issue overflow while respecting all fixed scratch and dual-header memory dependencies. After 72.854586 deterministic units of neighborhood solves, just three LOAD instructions competed for the two slots in cycle 1. The [saved calendar](calendar.json.gz) records one tick per source operation at this point.

The encoder uses both header layouts' symbolic scratch states immediately before that tick. When a scalar input has the same proved constant on both headers, a literal may be formed by an immediate add, a constant load, or arithmetic on available words. CP-SAT assigns one implementation to each instruction subject to all engine capacities, with a preference for keeping the original encodings. The encoder also permits a binary vector issue to use eight synchronous scalar slots.

In cycle 1 the encoder recovers the hash constant 3,042,594,569 by adding 914,682,355 to the already-live 2,127,912,214 on FLOW. The displaced FLOW instruction produces 32 by adding the rounds word 16 to itself on ALU. Two subsequent vector issues use synchronous scalar slots. The fixed-calendar encoding decisions took 0.00001629 deterministic units on OR-Tools 9.15.6755. This excludes the preceding calendar search. The [pinned result](kernel.json.gz) has ordered compact instruction-list SHA-256 `b7a87c948961d47829f6904c09d2f95417409a5ce4c93fc16314921af721996e`.

## Fixed-graph optimum

A separate [integer capacity certificate](target-880.json) rules out 880 cycles on this emitted tape's physical graph. The independent checker lifts dependencies under both headers, allows every operation to move anywhere in the 880-cycle horizon, and allows eligible vector issues to use eight synchronous ALU slots. The minimum priced work is **52,583**, against **52,572** available. The check uses 144 varying cutoffs, 237 implications and a max-flow value of 167. Together with the witness, this establishes **881 as the optimum for that graph and encoding family**. Different instructions, scratch addresses, lane grouping and memory dependencies can change the result.

The [memory-flow cut](memory-flow.md) isolates the producer versions behind this bound and checks an immutable-tree forwarding alternative. The [packet producer calendar](packet-producer-calendar.md) screens an alternate one-VLOAD layout and its setup resource requirements.

## Search from the prepared tape

The [native-to-881 command](native-cold-route.md) starts earlier in the lineage and discovers both calendar contractions from the generated 883-cycle reserve tape.

The search takes the prepared kernel JSON and discovers a shorter calendar from its physical operations and dependencies. It tries one-tick contractions at the head and tail, then moves overflow through overlapping CP-SAT windows. It uses the literal and vector encoder whenever the remaining overload could be resolved by changing issue engines. Successful output has strictly fewer executed bundles and preserves final memory and the write footprint under both header layouts. The report records consumed deterministic solver time and the emitted slots for every changed encoding.

```sh
study=docs/research/881-constant-issue
uv run python scripts/build_slot.py run --slot S --who constant-issue-search \
  --purpose "Discover a shorter physical calendar" --minutes 5 -- \
  uv run python -m scripts.research.constant_issue_search \
  "$study/prepared-source.json.gz" --deterministic-time 75 \
  --reference docs/research/882-affine-flow/kernel.json.gz --out /tmp/constant-issue-discovered.json
```

The deterministic budget covers the calendar and encoding solves. The search probes a bounded set of neighborhoods, so exhaustion gives an incomplete search.

## Replay and grading

Use the repository's build slot workflow for solver and grader invocations. The commands refuse to overwrite an existing output. For the price checker, supply the decompressed JSON produced by the encoder.

```sh
study=docs/research/881-constant-issue
uv run python -m scripts.research.constant_issue_repair \
  "$study/prepared-source.json.gz" "$study/calendar.json.gz" \
  --reference docs/research/882-affine-flow/kernel.json.gz --out /tmp/constant-issue-881.json
gzip -dc "$study/kernel.json.gz" | cmp - /tmp/constant-issue-881.json
scripts/check_upstream.sh --strict --kernel /tmp/constant-issue-881.json
uv run python -m scripts.research.retiming_price_certificate \
  /tmp/constant-issue-881.json "$study/target-880.json"
```

The [warm scratch-transfer control](warm-scratch-transfer.md) checks the archived issue clocks against the full maximum-forward-slack prepared graph and scores its own 881-cycle output.
