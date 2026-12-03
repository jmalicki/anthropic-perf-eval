# Recovering a Boolean vector selection from arithmetic

The pass finds eight-lane arithmetic results with Boolean operands. On each supported header it substitutes zero and one for the predicate, computes both results modulo 2³² and looks for contiguous scratch vectors already holding the false and true arms. For a multiply-add it compares affine forms with nonlinear expressions retained as opaque terms. A replacement VSELECT reads the same Boolean vector. The search retains up to four arm locations per result and header and intersects each site's recipes across the two headers.

The pass also finds scalar FLOW additions that could issue as ALU additions using a live register containing the immediate, or as literal LOADs for known results. It tries each vector substitution alone and with one scalar peer at the peer's original clock. It removes newly dead pure producers, checks non-FLOW capacities, rebuilds scratch RAW/WAR/WAW edges and schedules all FLOW jobs on their single issue port. The first pair with fewer live arithmetic lanes and a verified schedule is emitted. All memory operations keep their clocks. The verifier compares load base expressions and widths, final written memory and the complete write footprint under both headers. Optional original choices remain represented by retaining the source tape when the scan yields no verified improvement.

## Full-size result

The header-vector source has instruction digest `ab138af979fbec188cb7beceefab7b66a26c366a9b603a04af13666cc8673987`. Startup shifts produce later scalar results on both headers, retiring one early FLOW addition and one scalar ALU operation at tick 15. The inverse pass considered eight combinations to find a schedule. It replaced a tick-39 multiply-add with a VSELECT and transferred the surviving tick-15 FLOW address addition to the freed ALU slot. Seven of eight scalar copies of −6 became dead. The scalar address still uses the eighth copy. The source recipe regenerates the full header-vector tape from the startup-exchange result. [Header-vector compiler and replay](https://github.com/jmalicki/anthropic-perf-eval/pull/462)

The result has compact instruction digest `343392ed229cb393d09aa919f527cd1b21357970099e05084777e88a035973f2`. It saves 14 arithmetic lanes against the header-vector source. It executes 10,492 ALU, 5,267 VALU, 1,651 LOAD, 858 FLOW and 95 STORE instructions. Both actual interpreters ran 881 cycles at seeds 123 and 9241. They reproduced the expected output and wrote exactly 256 index words and 256 value words. Strict frozen grading and the two-header frame check passed.

At horizon 880, the first two price certificates require 52,550 against capacity 52,572 and 52,596 against capacity 52,600. A fresh price search with 12 head and 8 tail endpoints, an 8-unit deterministic budget and synchronous VALU shifts produced the included integer certificate. The independently checkable minimum is 2,261,370 against capacity 2,261,253. This proves 881 optimal for this fixed graph and encoding projection. An earlier input with no free ALU at tick 15 could not use the direct exchange. With the 312d46a7 graph, the extra FLOW created by the vector substitution pinned 658 jobs in the 657 clocks from 13 through 669.

## Replay

Supply the header-vector source with the input digest above and fresh output paths.

```sh
uv run python -m scripts.research.inverse_affine_flow "$header_vector_source" --out /tmp/inverse-affine-881.json
sh scripts/check_upstream.sh --strict --kernel /tmp/inverse-affine-881.json
uv run python -m scripts.research.retiming_price_certificate /tmp/inverse-affine-881.json docs/research/mixed-port-881/inverse-target-880.json
```
