# Joint packet bias selection on the 881-cycle tape

A two-bit address recipe can trade one vector multiply-add for two FLOW issues without adding packet loads. The calendar pass emitted one such group at 881 cycles, eight arithmetic lanes below the pinned source. Across the full graph it recognizes 56 eligible groups, of which 24 are R5 and 32 are R7. The 32 analogous R9 subtract tails require shifted palette values that the tape does not already provide.

## Recipe and checks

The source computes a bias `B = select(early, C1, C0)`, a partial address `m*a+B`, then a final address `w*late + partial`. The new recipe retains the original bias, selects a complementary bias from `C1+w` and `C0+w`, joins the biases with `late`, and computes the final address in one FMA. All identities are modulo 2³². The input must explicitly supply the height, batch size, and round count. A supplied node count must agree with the height. Both predicates must be proved Boolean, and the complementary palette vectors must already have definitions with the exact lane values under both benchmark headers. The subtract form uses a weight of −1.

The pass requires every lane of the final address to serve a packet reload. It preserves all consumers of that address, including non-reload users. It offers the alternative only when the original bias and partial address are private to the replaced chain. A separate choice converts an immediate add into a constant load only when both header analyses give the same exact word.

CP-SAT jointly selects recipes and engine assignments. Memory-access issues keep their original times. A new read must precede later overwrites of any mixed vector component that still shares storage after detaching the original versions. Unselected recipes and the original calendar are representable. Each transformed scratch operand must reach the expected original writer and lane or an explicitly introduced issue. Lowering checks this before and after allocating versions. The allocator first pins components outside the local conflict set. If that neighborhood fails, it uses the existing full allocator to propose alternate addresses, then retains original placements where the alternate assignment permits. It emits the incumbent on refusal and records the reason in the report.

## Results

| 881-cycle control | Maximum selected groups | Arithmetic lanes retired | Deterministic time |
| --- | ---: | ---: | ---: |
| Count-only, original FLOW immediates | 12 | 96 | <0.000001 |
| Count-only, optional literal loads | 16 | 128 | <0.000001 |
| Exact calendar, original FLOW immediates | 1 | 8 | 0.010 |
| Exact calendar, optional literal loads | 1 | 8 | 0.010057 |

The count-only rows constrain total LOAD and FLOW capacity. The exact calendar rows include timing and scratch edges with FLOW issues free to move. Other arithmetic remains fixed, apart from the final FMA at an eligible site. The 128-lane row is a resource opportunity bound, while the materialized 881-cycle tape saves eight lanes. The chosen site extends two palette lifetimes from cycles 158 and 159 to cycle 743. The guided allocator kept 4,372 components pinned and moved 5,485 original components. This introduces a different physical dependency graph for subsequent retiming. An independent radius-one run emitted a different single-site 881 witness at 4.467170 deterministic units and retained an open optimization bound. Both witnesses passed the strict frozen grader and protected-frame replay on both headers. A separate control restricted offers to original final issues through tick 560. It found no eligible placement even with a one-tick arithmetic radius and proved that result at 0.104609 deterministic units.

The same single-site recipe was also composed with four scalar literal folds on a modified 881 tape. A separate price experiment relaxed all issue times at horizon 880, including synchronous vector-to-scalar alternatives. Both emitted layouts still have a checked integer obstruction.

| Scratch allocation on the folded input | Coissue groups | Optimal continuous slack | Integer required / capacity |
| --- | ---: | ---: | ---: |
| [Full recolor](joint-packet-bias/full.kernel.json.gz) | 17,229 | 1.584415 | 6,790,483 / 6,788,921 |
| [Guided scratch repair](joint-packet-bias/guided.kernel.json.gz) | 18,262 | 0.456649 | 2,260,127 / 2,259,699 |

The two integer prices have different scales. The continuous slack uses the same objective in both controls. These bounds apply to the particular emitted graphs. The [full](joint-packet-bias/full-target880.json) and [guided](joint-packet-bias/guided-target880.json) integer certificates use the physical tapes and project synchronous vector shifts. The folded input and compared layouts are identified by compact instruction-list SHA-256 below.

- Folded input `79ec7694b028324c17242f91caff1a6ae5a57887679387522c403fe2f47e0bae`
- Full recolor `b0300965de236ed4671b537ec262ad2a0d873ca8843955a6089fc9226ed86d91`
- Guided scratch repair `34358e0aeea120d7e0e47366b361471bf3da524078e85238a1ca2b7303ba41f6`

For a separate full-size native control, the historical binary-only #412 configuration was rebuilt with 16 even R7 groups using its existing full-bias option. The native rebuild uses a different calendar and scratch assignment from the physical post-pass.

| Historical native configuration | Cycles | Arithmetic lanes | LOAD | FLOW |
| --- | ---: | ---: | ---: | ---: |
| Binary-only control | 883 | 52,621 | 1,652 | 861 |
| Binary-only with forced constant LOAD | 885 | 52,621 | 1,664 | 849 |
| 16 full bias groups | 903 | 52,493 | 1,652 | 893 |
| 16 full bias groups with forced constant LOAD | 901 | 52,493 | 1,664 | 881 |

Every native arm was checked against the reference in both layout simulators. The 128-lane reduction increases FLOW by 32 issues against its matched control. Constant LOAD conversion recovers 12 of those issues while using 12 additional LOAD slots.

## Reproduction

Use the [pinned 881-cycle kernel](881-constant-issue/kernel.json.gz) from #424. Its compact instruction-list SHA-256 is `b7a87c948961d47829f6904c09d2f95417409a5ce4c93fc16314921af721996e`.

```sh
gzip -dc docs/research/881-constant-issue/kernel.json.gz > /tmp/packet-bias-source.json
uv run python scripts/build_slot.py run --slot S --who packet-bias --purpose '881 packet recipe selection' --minutes 5 -- \
  uv run python -m scripts.research.joint_packet_bias /tmp/packet-bias-source.json \
    --report /tmp/packet-bias-report.json --out /tmp/packet-bias-881.json
uv run python scripts/build_slot.py run --slot any-build --who packet-bias-replay --purpose 'strict frozen replay' --minutes 3 -- \
  scripts/check_upstream.sh --strict --kernel /tmp/packet-bias-881.json
uv run python scripts/build_slot.py run --slot any-build --who packet-bias-frame --purpose 'both benchmark layouts' --minutes 3 -- \
  uv run python -m scripts.memory_contract_report --kernel /tmp/packet-bias-881.json \
    --contract frame-preserving --layouts all --enforce
```

Use `--count-only` with a report path in place of `--out` for a capacity control and `--no-literals` for the original immediate encodings. The optional `--radius` enlarges local ALU and VALU timing domains. The encoder reports any wall-clock interruption and records the consumed deterministic work.


Check either archived integer certificate with the same physical checker. The input tape is lifted independently under both headers.

```sh
kind=guided  # or full
assets=docs/research/joint-packet-bias
gzip -dc "$assets/$kind.kernel.json.gz" > "/tmp/packet-bias-$kind.kernel.json"
uv run python scripts/build_slot.py run --slot any-build --who packet-bias-price --purpose 'physical 880 price check' --minutes 3 -- \
  uv run python -m scripts.research.retiming_price_certificate "/tmp/packet-bias-$kind.kernel.json" \
    "$assets/$kind-target880.json"
```
