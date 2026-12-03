# Exchanging startup issue slots to hoist a uniform vector

The startup pass discovers a three-clock exchange on the 881-cycle tape produced by early uniform synthesis. It moves a scalar literal LOAD earlier, transfers the displaced literal to ALU, rematerializes a FLOW constant on LOAD, and transfers an ALU address add to FLOW. The earlier literal allows its vector broadcast to issue one clock earlier. The released vector slot produces eight copies of 4 at tick 2 from 2 + 2. This retires a broadcast at tick 23. To extend the new value's lifetime, the pass renames every complete operand using the earlier contents of its eight-word bank into an available bank. It rejects partial overlaps and checks final observable memory and write footprints on both headers before accepting. Dead-code elimination removes a literal LOAD and a FLOW immediate.

The search enumerates triples of startup clocks before the first priced arithmetic interval, pairs of literal loads, constant-producing FLOW additions, address readers and broadcasts. It accepts the first verified exchange that hoists a uniform result from that interval. Scalar/vector expression synthesis keeps a representative register per known value, and the prefix rename chooses the first available contiguous bank. These choices bound the search. The input remains selectable through the unchanged-tape fallback.

| Graph | Instruction digest | Original H880 price, capacity 52,572 |
|---|---|---:|
| Early uniform input | `c8715c1bf048ec89e85296c2c93f84dcd6f4381621e5ee4e859591afa6e6d130` | 52,571 |
| Startup exchange | `d024ade672c0f77789846222e02853def25ba8f2f24c6d460059ade6b4f704ed` | 52,562 |
| One more mixed-port selection | `312d46a75903a7491464c24028c3126d733a581b087275dd9c3af2b778d827a2` | 52,560 |

The final graph executes 10,500 ALU, 5,266 VALU, 1,652 LOAD, 859 FLOW and 95 STORE instructions. All three rows strictly grade at 881. The repeated selector exchanges two more ALU instructions for one LOAD and one FLOW. A cold attempt to contract this final graph to 880 exhausted 90.000036 deterministic units over 169 windows. The independent certificate supplied here subsequently proved that 881 is optimal on this fixed graph under the synchronous VALU shift projection. It requires 52,612 against capacity 52,600. It prices ALU at tick 1, combined arithmetic lanes at ticks 2 through 876, FLOW and LOAD at tick 0, and STORE at ticks 878 and 879. Different compiler-generated instruction graphs remain eligible for shorter schedules.

## Replay from the early uniform input

Use fresh output paths. The last checker validates the certificate against the newly generated graph.

```sh
price=docs/research/881-constant-issue/target-880.json
uv run python -m scripts.research.startup_port_exchange "$early_uniform" "$price" --out /tmp/exchange-881.json
uv run python scripts/build_slot.py run --slot S --who exchange-replay --purpose "select ports after exchange" --minutes 2 -- \
  uv run python -m scripts.research.priced_port_materialization /tmp/exchange-881.json "$price" --out /tmp/exchange-881-final.json
sh scripts/check_upstream.sh --strict --kernel /tmp/exchange-881-final.json
uv run python -m scripts.research.retiming_price_certificate /tmp/exchange-881-final.json docs/research/mixed-port-881/target-880-after-exchange.json
```
