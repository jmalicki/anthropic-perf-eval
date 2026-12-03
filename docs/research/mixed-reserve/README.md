# Mixing raw descendant reads into the 883-cycle reserve compiler

The native eight-round improvement from 481 to 468 cycles uses an address stored in a D5 record to read a raw D7 descendant directly. On the height-10, 256-item, 16-round reserve kernel, keeping the other groups' D7–D8 packet reads requires the entire D7 table to remain available. A group may visit any of its 128 parent rows. Promoting a single group therefore pays most of the setup cost. The original 883 compiler recipe remains the fastest full-run result in this experiment. [Eight-round fixed optima](https://github.com/jmalicki/anthropic-perf-eval/blob/acdaa25b/docs/research/raw-tree-anchor-fixed-controls.json)

The original D3, D5 and D7 tables occupy 24, 96 and 384 words of 512 available input words. Adding one D5 field per row needs 32 words and exceeds this space by 24. The prototype leases the final 24 tree words for the first eight D7 rows and keeps the remaining 360 D7 words at the beginning of the input arrays. The D3 table moves to input offset 360. At offset 384, each D5 vector read begins four words before its four-word row, placing the adjacent child fields at physical lanes six and seven. The last complete eight-word read ends exactly at input offset 512. D10 restores the 24 original tree words before a leaf can read them. Ordinary D7 users retain their three-word records and address carry. Promoted groups read the D5 anchor and select a raw D7 child. All programs below passed the complete 256-value and protected-frame checks with both headers on seeds 1, 7, 123 and 9241.

| Full 16-round compiler output | Cycles | Arithmetic lanes | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original reserve | **883** | 52,655 | 1,655 | 861 | 95 |
| Relocated three-word D5 | 902 | 52,673 | 1,679 | 860 | 98 |
| Four-word D5, zero promoted | 921 | 52,727 | 1,718 | 860 | 102 |
| One promoted, ordinary index recurrence | 926 | 52,825 | 1,728 | 855 | 102 |
| Four promoted, ordinary index recurrence | 915 | 53,049 | 1,752 | 844 | 102 |
| One promoted, raw pointer carried through D10 | 927 | 52,760 | 1,723 | 864 | 102 |
| Four promoted, raw pointer carried through D10 | 951 | 52,832 | 1,751 | 860 | 102 |
| FLOW anchor setup, zero promoted | 1,114 | 52,695 | 1,696 | 882 | 102 |
| FLOW anchor setup, one promoted, raw pointer carry | 1,116 | 52,728 | 1,704 | 883 | 102 |
| FLOW anchor setup, four promoted, raw pointer carry | 1,101 | 52,800 | 1,729 | 882 | 102 |

The relocation alone adds 24 LOAD and three STORE issues. Expanding D5 and writing the 32 anchor words adds another 39 LOAD, four STORE and 54 arithmetic lanes before promoting a group. With one group, preserving its later raw pointer reduces arithmetic by 65 lanes relative to rebuilding its index. That still leaves 33 lanes of marginal work above the zero-user four-word control. Implementing anchor setup through direct scalar FLOW immediate writes saves another 32 arithmetic lanes, but places more demand on startup FLOW. Each row uses the original reserve shift policy and selects the original R3 address forms by logical group. These are measured compiler schedules. Optimality for these 16-round graphs is open.

## Reproduction

Use the [ordinary anchor setup prototype](https://github.com/jmalicki/anthropic-perf-eval/commit/ad9eaa9c) or the [direct FLOW setup prototype](https://github.com/jmalicki/anthropic-perf-eval/commit/69651b86) to build the native extension using the project's release build slot. The two source revisions are research snapshots. The driver uses the extension on the Python import path and creates a new output directory for each run. The full instruction digests and per-engine issues are in the [receipt](receipt.json).

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot any-build --who mixed-reserve --minutes 2 --purpose 'emit and check mixed reserve' -- python docs/research/mixed-reserve/replay.py /tmp/mixed-reserve-run --layout anchored --promoted 1 --carry
```

For the initial controls select `--layout original` or `--layout relocated`. Under the anchored layout `--promoted 0` isolates setup. Omitting `--carry` measures the ordinary index recurrence.
