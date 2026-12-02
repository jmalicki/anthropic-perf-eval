"""Supply-chain pinning of CI and pre-commit cannot regress.

Every `uses:` in .github/ (workflows and composite actions) that names another repository must
pin a full 40-hex commit SHA, not a tag or branch (`@v5`, `@stable`, `@main` can be moved to
different code by whoever controls the repository). Local actions (`./...`) are exempt. Every
remote pre-commit hook repo must pin `rev:` to a full commit SHA (pre-commit's frozen form).

Plain text parsing, no YAML dependency: `uses:` and `rev:` values are single tokens.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHA = re.compile(r"^[0-9a-f]{40}$")


# The trailing comment that names the pinned version, e.g. `# v5.1.0`, `# v1`, `# frozen: v0.17.6`.
# Dependabot only rewrites a comment that ends with the old version, so require that form.
VERSION_COMMENT = re.compile(r"#\s*(?:frozen:\s*)?v?\d+(?:\.\d+)*\s*(?:\(.*\))?\s*$")


def _values(path: Path, key: str) -> list[tuple[int, str, str]]:
    """(line number, value, rest of the line after the value) for every `key:` line."""
    pattern = re.compile(rf"^\s*(?:-\s+)?{key}:\s*['\"]?([^\s'\"#]+)['\"]?(.*)$")
    return [
        (n, m.group(1), m.group(2))
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if (m := pattern.match(line))
    ]


def unpinned_uses(root: Path = ROOT) -> list[str]:
    bad = []
    for path in sorted((root / ".github").rglob("*.y*ml")):
        for line, ref, rest in _values(path, "uses"):
            if ref.startswith("./") or ref.startswith("docker://"):
                if ref.startswith("docker://") and "@sha256:" not in ref:
                    bad.append(f"{path.relative_to(root)}:{line}: {ref} (docker image without @sha256 digest)")
                continue
            _, _, version = ref.partition("@")
            if not SHA.match(version):
                bad.append(f"{path.relative_to(root)}:{line}: {ref}")
            elif not VERSION_COMMENT.search(rest):
                bad.append(f"{path.relative_to(root)}:{line}: {ref} (no trailing `# vX.Y.Z` version comment)")
    return bad


def unpinned_precommit_revs(root: Path = ROOT) -> list[str]:
    path = root / ".pre-commit-config.yaml"
    if not path.exists():
        return []
    return [
        f"{path.name}:{line}: rev {rev}"
        for line, rev, rest in _values(path, "rev")
        if not SHA.match(rev) or not VERSION_COMMENT.search(rest)
    ]


def test_every_action_is_pinned_to_a_commit_sha():
    bad = unpinned_uses()
    assert not bad, (
        "Pin these to a full commit SHA with the version in a trailing comment, e.g. "
        "`uses: actions/checkout@<40-hex sha>  # v5.1.0` (resolve it with "
        "`gh api repos/OWNER/REPO/commits/TAG --jq .sha`):\n  " + "\n  ".join(bad)
    )


def test_every_precommit_rev_is_frozen():
    bad = unpinned_precommit_revs()
    assert not bad, (
        "Use pre-commit's frozen form: `rev: <40-hex sha>  # frozen: vX.Y.Z` "
        "(`pre-commit autoupdate --freeze`):\n  " + "\n  ".join(bad)
    )


def test_checker_flags_tags_and_branches(tmp_path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "x.yml").write_text(
        "jobs:\n  a:\n    steps:\n"
        "      - uses: actions/checkout@v5\n"
        "      - uses: dtolnay/rust-toolchain@stable\n"
        f"      - uses: astral-sh/setup-uv@{'a' * 40}  # v7\n"
        "      - uses: ./.github/actions/local\n"
        f"      - uses: org/repo/.github/workflows/reusable.yml@{'c' * 40}  # v2.0.0\n"
        "      - uses: org/repo/.github/workflows/floating.yml@main\n"
        f"      - uses: org/nocomment@{'d' * 40}\n"
    )
    composite = tmp_path / ".github" / "actions" / "local"
    composite.mkdir(parents=True)
    (composite / "action.yml").write_text(
        "runs:\n  using: composite\n  steps:\n"
        "    - uses: actions/cache@v4\n"
        f"    - uses: actions/cache@{'e' * 40}  # v4.3.0\n"
    )
    (tmp_path / ".pre-commit-config.yaml").write_text(
        f"repos:\n  - repo: x\n    rev: v1.2.3\n  - repo: y\n    rev: {'b' * 40}  # frozen: v1\n  - repo: local\n"
    )
    assert [b.split(": ", 1)[1] for b in unpinned_uses(tmp_path)] == [
        "actions/cache@v4",  # composite action
        "actions/checkout@v5",
        "dtolnay/rust-toolchain@stable",
        "org/repo/.github/workflows/floating.yml@main",  # reusable workflow
        f"org/nocomment@{'d' * 40} (no trailing `# vX.Y.Z` version comment)",
    ]
    assert unpinned_precommit_revs(tmp_path) == [".pre-commit-config.yaml:3: rev v1.2.3"]
