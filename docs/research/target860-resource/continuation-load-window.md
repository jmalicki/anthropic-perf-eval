# Why two bank reloads per group do not fit the 883-cycle program at 860

The 861-cycle public program stages two things in memory for each group of eight items. One vector load supplies the child used in round 6. Another supplies the addresses used by the round 7 gathers. On the native 883-cycle program, simply adding those 64 LOAD issues gives 1,719, one below the nominal 860-cycle capacity of 1,720. The last loads have to issue early enough to use their results. Accounting for those deadlines rules out this combination even if the replacement makes all its other new work free.

## What the two programs load

These counts use executed machine instructions. A vector issue counts once even when several lanes contribute evidence. A round is numbered from zero.

| Source or consumer of the LOAD | Native 883 | Public 861 |
| --- | ---: | ---: |
| Direct node gathers in rounds 3, 5, 7, 9, 10 and 14 | 1,536 | 1,504 |
| Child bank for round 6 | 0 | 32 |
| Address bank for round 7 | 0 | 32 |
| Initial Tree suppliers used through round 8 | 64 | 65 |
| Initial Values suppliers | 32 | 32 |
| All other LOAD issues | 23 | 19 |
| **Total** | **1,655** | **1,684** |

The reference adds 64 bank reloads but pays for part of them by avoiding 32 direct node gathers in round 14, on items 224 through 255. It uses one more initial Tree supplier and four fewer miscellaneous LOADs. Together these changes account for its entire net increase of 29. Both bank cohorts reload data from intervening stores. [Public program provenance](../public-kernels/README.md)

## The dependency that sets the deadline

The checker follows the actual value used by each of the 256 final stores. From a LOAD supplying the round 14 node, the node mix, remaining hash operations, and final store require at least **19 subsequent ticks**. Keeping the measured round 15 selector and its dependencies raises that to **21**. The proof uses producer-to-consumer edges. Idle time between the original instruction dates contributes nothing to either number. For earlier rounds it traces how the hash output supplies the next round's value operand. To identify the initial Tree suppliers it follows the selected data word back through the intervening stores and reloads.

The hypothetical replacement keeps the 1,632 distinct native gathers and initial suppliers in the table. Each of the 32 groups gains two distinct LOAD issues. The first must supply that group's round 6 node, and the second must supply the address used to gather its round 7 node. This places **1,696** issues upstream of round 14. Under the 19-tick tail they must fit in the first 841 ticks, with only 1,682 LOAD slots. With the observed selector the first 839 ticks offer 1,678 slots.

| Preserved suffix | Earliest possible finish | LOADs that must be removed to admit 860 | Maximum groups with both new reloads if all 1,632 existing issues stay |
| --- | ---: | ---: | ---: |
| Hash value path | 867 | 14 | 25 |
| Hash value path and terminal selector | 869 | 18 | 23 |

These are necessary conditions. The checker also prices earlier deadlines by sorting the required issues by decreasing remaining path length. If the first `k` issues each have at least `t` ticks remaining, completion requires at least `ceil(k / 2) + t` ticks. Issuing in that order attains the bound in the relaxation where every issue is immediately ready and only the LOAD engine has a capacity limit. On these tapes the full cohort sets the strongest deadline. Charging four additional observed LOADs that materialize hash literals raises the floors to 869 and 871 respectively. Rematerializing those literals removes that additional charge.

There is a simple way to express this trade in a choice model. Let `g` groups use both bank reloads and let `s` groups each retire eight independent round 14 gathers. If the 21-tick suffix survives and all the other counted issues stay, the early-window condition is `1632 + 2g − 8s ≤ 1678`. Thus using both banks for all 32 groups requires changing at least three late groups. Any newly introduced LOADs with this deadline would also need to be charged.

A compiler can change the set of required gathers, derive a child or address in registers, or change the suffix. Each calls for a new bound. In particular, a second reload used only in round 15 would have a different deadline. A witnessed execution suffices to reject a proposed 860 guarantee for a family that preserves these operations and dependencies. This calculation gives no global lower bound for equivalent programs.

## Which trade the native compiler can make today

Three ordinary compiler variants use a scratch lookup in place of eight round 14 gathers per changed group. The checker replays the actual tapes first, then prices the hypothetical 64 additional bank reloads against each tape's surviving dependencies. The physical programs in the second column contain the scratch rewrite alone. [Compiler change and replay study](https://github.com/jmalicki/anthropic-perf-eval/pull/827)

| Round 14 rewrite | Physical cycles | LOADs retired | FLOW issues | Extra arithmetic lanes vs. 883 | LOAD floor with both banks, value path / with selector |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original | 883 | 0 | 861 | 0 | 867 / 869 |
| Two groups, selects | 914 | 16 | 895 | 176 | 859 / 861 |
| Two groups, FMA leaves | 930 | 16 | 871 | 380 | 859 / 861 |
| Four groups, FMA leaves | 929 | 32 | 881 | 556 | 851 / 853 |

With the selector retained, changing two groups leaves a deficit of two early LOAD slots. Changing four leaves 14 early slots free. The measured four-group program already needs 881 FLOW issues on a machine with one FLOW slot per tick, and it increases arithmetic demand. A useful next compiler choice is a cheaper way to provide the late nodes alongside the early address transformation. It should compete with direct gathers in the same model, with the LOAD deadline, FLOW issues, arithmetic lanes and scratch all charged. The separate native graph with a checked 880-cycle implementation remains the full-workload incumbent. [Physical 880](https://github.com/jmalicki/anthropic-perf-eval/pull/506)

## Reproduction

Use the project Python environment and the repository root as the working directory. The native tape and the three compiler-generated comparison tapes are included here. The public archive is optional and can be reconstructed from the pinned source using the [archive instructions](../public-kernels/README.md). Native traces use seeds 123 and 9241 on seven- and eight-word headers. Public traces use the frozen seven-word header. Each trace checks the simulated cycle count and the final Values array against the reference implementation. The calculation uses no CP-SAT search budget.

```sh
study=docs/research/target860-resource
PYTHONPATH=. python "$study/continuation_capacity.py" \
  --public artifacts/public-kernels/861.kernel.json \
  --terminal "$study/terminal-tapes/r14-2group-all-select.json.gz" \
  --terminal "$study/terminal-tapes/r14-2group-max-fma.json.gz" \
  --terminal "$study/terminal-tapes/r14-4group-max-fma.json.gz"
```

[Recorded measurements](continuation-load-window.json)
