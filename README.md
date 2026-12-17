# VLIW SIMD kernel optimization

[![CI](https://github.com/jmalicki/anthropic-perf-eval/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/jmalicki/anthropic-perf-eval/actions/workflows/ci.yml)

This repository is a compiler and scheduler for a performance take-home. It generates a tree-traversal and hashing kernel for a custom VLIW SIMD machine (`problem.py`), with the goal of the fewest cycles. The benchmark is 16 rounds, batch 256, tree height 10. Cycles are always benchmark simulator cycles, one number per kernel. The original scalar baseline takes 147,734.

**Best result: 880 simulator cycles (167.9x)** (graded execution contract, frame-preserving memory contract, passes the unmodified upstream tests; reproduced from main). It ties Sakauma's public 880, which passes the same tests but is not frame-preserving. The best known result is lower: per the project maintainer, a verified 860-cycle score has been published on the same contract, with the kernel unpublished. The best of each approach, its contract and how to reproduce it: [docs/PERFORMANCE.md](docs/PERFORMANCE.md). Evidence-backed hypotheses and outstanding proof obligations toward 860: [compiler-frontier-closeout.md](docs/research/compiler-frontier-closeout.md).

## Start here

Run `uv run generate_ssa_kernel.py --help` for common build and validation options, `--help all` for the full tuning reference, or `--debug-ablation help` for controlled experiments.

- **Performance:** [docs/PERFORMANCE.md](docs/PERFORMANCE.md). The best kernel of each approach, contracts, reproduction commands and what limits each one.
- **History:** [docs/PROGRESS.md](docs/PROGRESS.md). Earlier native milestones (902 to 891) and how they reached main.
- **Architecture:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). How a kernel is built today, and the macro/micro CP-SAT design, with implemented parts kept apart from design-only parts.
- **The 880 kernel:** [docs/REFERENCE_880_KERNEL.md](docs/REFERENCE_880_KERNEL.md). The public kernel we compare against, round by round, and what we reproduce.
- **Proposed cleanup:** [docs/DOCS_CLEANUP_PROPOSAL.md](docs/DOCS_CLEANUP_PROPOSAL.md). Which docs and artifacts to keep, consolidate or archive. Nothing has been moved.

## Also

- [docs/README.md](docs/README.md): index of all documentation.
- [CLAUDE.md](CLAUDE.md): build, test and CI commands, generator options, and project skills.
- [BUGS.md](BUGS.md): known bugs.
