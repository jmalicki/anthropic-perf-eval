# Deferring low address bits at the raw D9 and D10 gathers

Both raw gathers can keep one LOAD per item while moving the low address bits into payload selection. A physical eight-item fixture checks both payloads and the frame across 64 cases per header, covering all four branch combinations. The pinned 881 calendar does not offer a profitable placement for these readouts. Its one relaxed direct candidate disappears when the terminal VLOADs must preserve both scratch fields.

## Address and readout choices

The native tape has 32 D9/D10 address pairs under both headers. Each D9 vector subtraction feeds eight VLOADs and the D10 FMA. The D10 FMA feeds eight more VLOADs. The original payloads read lane 7. One D9 VLOAD also has a lane-0 reader, so the calculator retains its original group.

Let `B` be the physical tree base, `R` the D9 window for the right child, and `b8` and `b9` the complemented branch bits. The native D9 read starts at `R−b8`. Its terminal start is `2(R−b8)+(9−B)−b9`. The paired form loads at `R` and reads lane `7−b8`. Its terminal starts at `2R+(9−B)−2b8` and reads lane `7−b9`. The right edge of every eight-word read stays in the original tree.

The original-bias alternative keeps the native D10 bias select and feeds the unadjusted D9 region into the D10 FMA. Its terminal payload port is then `7−2b8`. It uses ports 5 and 7 and needs no new palette. The adjacent-port route instead needs `7−B` as its additional terminal bias vector. The pinned palette contains `9−B` and `8−B`.

For direct placement, loads into a scratch stream issue from higher to lower destinations. A later overlapping VLOAD leaves the earlier high payload fields intact. Adjacent ports 6 and 7 require destination spacing at least two, so two parity streams feed two VSELECTs. The 5 and 7 pair requires spacing at least three, so three streams feed three VSELECTs. A separate ancestor-record study uses the same scratch lifetime constraint. [Native field placement](../packet-field-placement/README.md)

| Readout | Arithmetic lanes per selected group | Additional FLOW | Additional LOAD | Additional STORE |
|---|---:|---:|---:|---:|
| Adjacent direct pairs | −8 | 4 | 0 | 0 |
| Original bias with terminal gap two | −8 | 5 | 0 | 0 |
| Two adjacent store banks | −8 | 2 | 2 | 24 |

The bank row charges the two payload transfers. It also needs bank setup and an owner. The physical fixture saves and restores 24 backing words with three VLOADs and three VSTOREs. Its two bank address vectors enter through the fixture interface, and the native bank builder needs 17 scalar setup additions for those addresses. At 861 cycles the original tape leaves five FLOW slots, so the bank route can apply at most twice with other FLOW work fixed. This cannot repay the address setup.

## Pinned-calendar screen

The CP-SAT projection chooses whole groups. It keeps the native predicates and the users of both payload XORs fixed, and allows the selected group’s raw LOADs and payload XORs to change clocks. The new D10 FMA can run before the D9 hash has produced `b9` when its bias uses `b8`. Background FLOW can move within a specified radius subject to its scratch dependency rows. For the adjacent direct and adjacent bank routes, the terminal bias selects of eligible but unselected groups retain their native clocks. The original-bias route includes those selects in the movable background.

The projection grants the setup constants and permits later allocation of the new scratch values. Its bank route grants memory ownership and omits cross-bank ordering and per-item STORE data readiness. It prices each banked payload XOR as eight scalar ALU issues. The physical bank fixture uses one vector VALU XOR after each reload, so the zero-group rows apply to the scalar-mix encoding in the projection.

| Route | Background FLOW radius | Required packet-write order | Maximum groups | Deterministic time |
|---|---:|---|---:|---:|
| Adjacent direct | 0 | Free | 0 | 0.0000375 |
| Adjacent bank | 0 | Free | 0 | 0.000645 |
| Adjacent direct | 4 | D9 only | 1 | 0.017828 |
| Adjacent direct | 4 | D10 only | 0 | 0.002043 |
| Adjacent bank | 4 | Free | 0 | 0.018724 |
| Adjacent direct | 12 | Both | 0 | 0.003027 |
| Original bias, terminal gap two | 12 | D9 only | 0 | 0.054082 |
| Original bias, terminal gap two | 12 | Both | 0 | 0.041796 |

The one group in the relaxed screen is group 27 in native D9 issue order. It has eight lanes of gross credit before the additional terminal bias vector, which costs eight lanes when formed from the existing vector palette. The strict terminal order closes the scratch-retention gap. These are scoped results on a pinned-background calendar. Full 880 feasibility has a different scope that allows broader clock changes and different terminal representations.

```sh
tape=docs/research/881-constant-issue/kernel.json.gz
uv run python -m scripts.research.paired_raw_window_witness
uv run python scripts/build_slot.py run --slot S --who paired-raw \
  --purpose 'Native two-hop calendar' --minutes 3 -- \
  uv run python -m scripts.research.paired_raw_window_calendar "$tape" \
  --flow-radius 4 --order 9 --order 10
```

Use `--route bank` or `--route original-bias` to reproduce the other choices. Omitting one of the `--order` flags leaves that gather’s physical order free.
