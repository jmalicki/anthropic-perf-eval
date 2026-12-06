# Ordinary 883 and the faster reference programs

The 883 compiler reserve and the 861 and 864 reference tapes execute
the same 40,960 hash arithmetic lanes, 768 hash-tail repairs and
4,096 node-mixing XORs on both matched frozen inputs. Most of the
remaining difference is the address chain. All counts below come from
the digest-pinned instruction streams and the same word-level role
classifier. The earlier [895 attribution](../lane-attribution-895-vs-public.md)
also measured child-arm duplication, which this native 883 already avoids.

| Tape | Cycles | ALU | VALU | LOAD | STORE | FLOW | Pooled arithmetic | Idle arithmetic |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Ordinary native | 883 | 10,471 | 5,273 | 1,655 | 95 | 861 | 52,655 | 325 |
| Reference 861 | 861 | 10,307 | 5,149 | 1,684 | 1,434 | 849 | 51,499 | 161 |
| Reference 864 | 864 | 10,321 | 5,168 | 1,688 | 530 | 851 | 51,665 | 175 |
| Native dual16 | 887 | 10,496 | 5,203 | 1,715 | 541 | 860 | 52,120 | 1,100 |

The ordinary fixed-engine count floor is 879. Five synchronous
binary VALU-to-ALU shifts suffice in the count model to reach the
pooled floor of 878. The reference floors are 859 and 862 before
adding precedence, placement or live-range constraints. The 22-cycle
native-to-861 gap is exactly 1,156 fewer executed lanes plus 164
fewer idle lanes. The 19-cycle native-to-864 gap is exactly 990
fewer executed lanes plus 150 fewer idle lanes. At the observed
endpoints of the fully occupied arithmetic interval, startup explains
153 or 145 of those idle differences, and the tail explains six in
each case. This accounting gives no separate retiming speedup.

## Comparing a new instruction family

Start with the digest-pinned programs in the local public kernel cache. Replay the fastest relevant implementations and the current native control on the same inputs. Follow executed producers and consumers across memory and control transfers. Count distinct instructions as well as uses, including address setup, memory traffic and any restoration needed for the native contract.

Express the observed relationship as a transformation on ordinary program values. Compare CP-SAT rescheduling of the original, forced transformation and open choice with matched deterministic budgets. Report the replayed schedule, proven bound and the choices covered by the bound. Record any borrowed input or unpriced producer separately from executable results.

## The paired representation budget

| Address role | Native | Reference 861 | Reference 864 |
| --- | ---: | ---: | ---: |
| R3 | 272 | 256 | 256 |
| R5 | 448 | 256 | 256 |
| R7 | 512 | 0 | 256 |
| R9 | 512 | 256 | 256 |
| R10 | 256 | 256 | 256 |
| R14 | 256 | 224 | 256 |
| **Total** | **2,256** | **1,248** | **1,536** |

The 861 saves 1,008 address lanes. Its 192 fewer broadcast lanes
come with corresponding changes to scalar setup and tree preparation.
Counting those helper roles together gives a net saving of 143–158
across the two seeds. The 864 saves 720 address lanes and 222–241
helper lanes. This groups work that moves between roles when
the producer representation changes. It does not assume independent
removal of broadcasts and their producers.

At 860 the native tape exceeds pooled capacity by 1,055 lanes, with
151 ALU and 113 VALU issues separately over budget before rebalancing.
The 861 arithmetic credits leave a joint R5/R7/R9 opportunity
worth 1,103–1,118 lanes including shared helpers, with only 48–63
lanes to pay for unfinished work. Every passing subset in this
credit model includes those three stages. Keeping R5's signed D5
advance, R7's stored-pointer routing and the matching R9 carry
together is therefore material. Dropping any of the three fails
even if the full net helper saving and the other measured address
credits are granted. The entire 864 address-plus-helper package
still misses by 94–113 lanes. [Signed address and packet geometry](../affine-bit-join-861.md) ·
[Native R7 loaded-pointer audit](https://github.com/jmalicki/anthropic-perf-eval/pull/723) ·
[Native two-anchor pooled control](https://github.com/jmalicki/anthropic-perf-eval/pull/699)

The raw 861 also uses 29 more LOADs and 1,339 more STOREs. Both
faster tapes change 518 protected words in these executions. The
verified stronger-frame repairs take 912 and 903 cycles, respectively,
and the repairs' additional LOAD issues push each beyond 1,720.
The tested full-frame native composition, two-anchor dual16, already
retires 592 address lanes against ordinary 883. It realizes the entire
measured R3, R5 and R9 address reductions and 128 of the 512 R7 lanes.
It spends 57 extra lanes outside the address role, leaving a net
reduction of 535. The remaining deficit is 520 lanes.
Against 861 it still pays 384 extra R7 and 32 extra R14 address lanes,
plus 162–176 extra shared helper lanes. The R7 and helper credits
alone exceed the remaining deficit by just 26–40 lanes. That is a
narrower follow-on hypothesis for the working native representation,
with no FLOW slack in its existing issue mix. Even if the remaining
R7 address work were free, the native arm would still need 136
arithmetic lanes. Replacing 17 broadcasts by 17 one-shot VLOADs
would use 12 more LOADs than its five spare slots, before paying to
produce their contents. At 860 it therefore needs actual shared
setup or a compensating LOAD reduction. The arithmetic credits identify
a coupled representation with a large enough measured raw saving.
They do not establish that its setup, storage and exact frame can
be produced within the remaining native budget. No new equivalent
lowering covering that gap was established here. [861 repair](../public-861-frozen-frame.md) ·
[864 repair](../public-864-frozen-frame.md)

## Reproduce

The [public kernel cache procedure](../public-kernels/README.md)
provides the two reference instruction files. The command below
verifies the four ordered instruction digests, checks the reference
Values on seeds 123 and 9241, and records executed lane roles,
resource capacities and the enumerated stage-credit subsets.

```sh
PYTHONPATH=. python -O docs/research/reference-stage-gap/compare.py \
  docs/research/target860-resource/native.kernel.json.gz "$TAPE861" "$TAPE864" \
  --dual16 docs/research/interleaved-pooled-retiming/dual16-887.json.gz
```

[Recorded result](receipt.json)

The [instruction-family traces](instruction-families.md) follow the reaching operands of the R5, R7 and R9 address operations in the 861, 864, 865 and 880 programs and the current native 883 tape.

The [vector select operand trace](select-suppliers.md) shows how often each of the four public programs and the native 889 implementation obtains an eight-lane arm from a broadcast, a reload, or a scratch window combining a reload with its scalar producer.
