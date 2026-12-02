# VLIW SIMD kernel optimization

[![CI](https://github.com/jmalicki/anthropic-perf-eval/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/jmalicki/anthropic-perf-eval/actions/workflows/ci.yml)

This repository is a compiler and scheduler for a performance take-home. It generates a tree-traversal and hashing kernel for a custom VLIW SIMD machine (`problem.py`), with the goal of the fewest cycles. The benchmark is 16 rounds, batch 256, tree height 10. Cycles are always benchmark simulator cycles, one number per kernel. The original scalar baseline takes 147,734.

**Current native result: 891 simulator cycles** (graded contract, [891 plan](docs/studies/stage1-graded-891-plan.json)). The 888-cycle frame-preserving donor reconstruction and the conditional 860 resource budgets have different scopes. [Results, evidence-backed hypotheses and outstanding proof obligations](docs/research/compiler-frontier-closeout.md)

## Start here

- **Status:** [docs/PROGRESS.md](docs/PROGRESS.md). The 891 plan, earlier native milestones, and their reproduction commands.
- **Architecture:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). How a kernel is built today, and the macro/micro CP-SAT design, with implemented parts kept apart from design-only parts.
- **The 880 kernel:** [docs/REFERENCE_880_KERNEL.md](docs/REFERENCE_880_KERNEL.md). The public kernel we compare against, round by round, and what we reproduce.
- **Proposed cleanup:** [docs/DOCS_CLEANUP_PROPOSAL.md](docs/DOCS_CLEANUP_PROPOSAL.md). Which docs and artifacts to keep, consolidate or archive. Nothing has been moved.

## Also

- [docs/README.md](docs/README.md): index of all documentation.
- [CLAUDE.md](CLAUDE.md): build, test and CI commands, generator options, and project skills.
- [BUGS.md](BUGS.md): known bugs.
