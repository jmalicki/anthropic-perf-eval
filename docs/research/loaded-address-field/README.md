# Reuse a loaded address field

The opt-in `--transform loaded-address-field` pass substitutes a field of a live packet VLOAD for an exclusive arithmetic address pack. The original consumer is an ordinary scalar-addressed LOAD or VLOAD. The transform follows SSA definitions and preserves the original memory operations and their annotations.

For a lane, the checker evaluates the packet start and the synthesized address under the same assignment to their source Boolean values. The prototype covers up to two independent Boolean values per lane. For each case, the existing stored-pointer analysis requires a previous store to initialize the selected field, checks all possibly overlapping stores and their scheduling annotations, and bounds the reaching value. The case passes only if that bound is the exact synthesized address. The transform requires all consumers of the pack to pass. It rewires their addresses through the existing vector lane aliases and lets SSA surgery remove unused arithmetic. Surgery refuses an edit if it would also drop a potentially faulting load or division. The proof requires the reserved zero register to have no writes.

The independent fixture uses four eight-word records in a disposable index area. Each has an arithmetic target pointer and a payload. Eight independent pairs of predicate bits choose the records. The program uses each VLOAD's payload and pointer in both arms. The original arm also synthesizes the eight arithmetic addresses with two vector FMAs. Each result combines the payload, pointer and data loaded from that address. Both layouts have the same relative arrays under seven- and eight-word headers. The test computes the full expected memory directly, including the records and output, and tests four inputs per layout. Separate negative fixtures change an initialized field, overwrite it before the VLOAD, put a fault on the removed path, or write the reserved zero register.

Both arms used the normal CP-SAT scheduling and lowering pipeline with fixed instructions, a four-unit deterministic limit, one worker, seed 0, and the same 1,535-word scratch budget. Constants used LOAD in both arms, and VALU shifting was disabled. CP-SAT proved the best makespan separately for each program. Independent replay of the lowered bundles checked the full memory image in all eight fixture cases.

| Program | Vector FMAs | CP-SAT objective and bound | Lowered cycles | Deterministic time consumed |
| --- | ---: | ---: | ---: | ---: |
| Original arithmetic addresses | 4 | 21 | 21 | 0.011808 |
| Reused packet fields | 2 | 22 | 22 | 0.229013 |

The rewritten target loads depend on the packet loads. In this fixture the new dependency costs a cycle despite removing arithmetic. The opt-in pass supports testing this representation when the scheduling benefit depends on the surrounding program.

Full benchmark integration requires first materializing suitable pointer fields and accounting for their storage and setup. This prototype establishes the reuse proof for inputs whose existing SSA stores and loads provide the fields.

```sh
./scripts/test.sh rust-shallow loaded_address_field::tests -- --nocapture
```
