# Reload-bank count on the native 889-cycle plan

`--packet-grandchild-reload-banks` caps the distinct reload windows used by
`packet-grandchild-bank`. Its saved-plan key is `packet_grandchild_reload_banks`.
The usual cap is four. The transform still checks both reload and discard leases
at every site before reusing a window. This choice is separate from the number of
selected grandchild sites and from sharing their discard window.

The full benchmark used the graded contract, 16 rounds, 256 values, child sites
`[6, 1]` and `[6, 2]`, and the 889 plan's R3 address forms. Each row passed symbolic
replay and simulation for both layouts.

| Stagger | One bank | Two banks | Three banks | Four banks |
| ---: | ---: | ---: | ---: | ---: |
| 8 | 892 | 891 | 929 | 929 |
| 9 | 889 | 890 | 890 | 889 |
| 10 | 889 | 890 | 890 | 890 |

At matched stagger 10, one bank reduces the result from 890 to 889 cycles,
arithmetic lanes from 53,070 to 53,043, loads from 1,661 to 1,660, and peak scratch
from 1,467 to 1,429 words. At stagger 9, one bank ties four banks at 889 cycles and
uses 1,512 peak words against 1,483. The best cycle count across the comparison
is 889 with either count. Among the tied witnesses, the one-bank, stagger-10 plan
has the lowest measured scratch and arithmetic work.

To reproduce the matched comparison, run the standard greedy neighbourhood driver.

```sh
uv run python -m scripts.research.greedy_neighbourhood \
  --plan docs/studies/stage1-graded-889-plan.json \
  --variant-set packet_grandchild_reload_banks=1 \
  --only plan/justify10 stagger8/justify10 stagger10/justify10
```

Eight follow-up builds tried form `c` at R3 groups 2, 24, 24 and 27, or 2, 24 and
27. The two reference schedules were one bank at stagger 10 and four banks at
stagger 9. Each build took 890 cycles.

The [one-bank plan](stage1-graded-889-one-reload-bank-plan.json) records the instruction
and kernel digests, arithmetic lane count, load count, and peak scratch. Its CI
pin rebuilds the plan and checks the unmodified strict upstream harness and its
frame-preserving check. Normal refine carries the reload-bank count through its
seed and saved plan.
