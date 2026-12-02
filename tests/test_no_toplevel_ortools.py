"""No test module may load pip OR-Tools in the main pytest process at collection time.

The pip `ortools` wheel and the `scheduler_rs` extension segfault when both are loaded in one
process (tests/test_count_bounds.py, tests/acceptance_cases.py). Tests that need OR-Tools run a
`*_cases.py` file in a child pytest; the main process must never import `ortools` while it
collects. This test walks every collected test file and, transitively, every repository module
it imports at module level (statements outside function bodies, `if TYPE_CHECKING:` excluded),
using the AST only: nothing is imported. It fails if `ortools` is imported anywhere on that
closure and prints the import chain.

Imports inside a test file's functions count too: test functions run in the main pytest process,
so a test that imports an OR-Tools-loading module inside its body crashes just the same (seen in
tests/test_packet_half_select.py, now a child run). Imports inside the functions of library
modules (solver/, scripts/, verification/) are not followed: whether they run depends on which
functions a test calls, which the AST does not show; following them all flags about 70 more test
files, most of which never call the lazy path. A test that needs OR-Tools runs it in a child
pytest (`*_cases.py`, see tests/test_count_bounds.py).
Generated protobuf modules (`from ortools.sat import cp_model_pb2`) are allowed: they load no
native code. Checked on macOS with the project venv: `cp_model_pb2` imports cleanly next to
`scheduler_rs` in either order, while `ortools.sat.python.cp_model` exits with SIGSEGV (139) in
either order.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Where a bare `import name` can resolve: the repository root (pytest's rootdir and the scripts'
# sys.path inserts), tests/ (no __init__.py, so pytest puts it on sys.path), scripts/ and
# scripts/research/ (scripts and tests insert them before importing sibling modules).
SEARCH_ROOTS = [ROOT, ROOT / "tests", ROOT / "scripts", ROOT / "scripts" / "research"]

# Test files that the main suite never collects in-process. Each entry needs a reason.
ALLOWED_TEST_FILES: dict[str, str] = {}

# Baseline: test files on main (2026-12-01) whose module-level imports already reach ortools.
# On Linux CI the pip wheel and scheduler_rs happen to coexist; on macOS (the development
# machines) importing both segfaults, so a local `./scripts/test.sh python` crashes while
# collecting these. Each owner is told; a file leaves this list in the PR that fixes it (the
# test fails if a listed file no longer violates, so the list only shrinks).
KNOWN_VIOLATIONS = {
    "tests/test_boundary_choice.py",
    "tests/test_core_guided_retiming.py",
    "tests/test_core_local_binding.py",
    "tests/test_count_bounds_handoff.py",
    "tests/test_count_const_forms.py",
    "tests/test_deep_xor_domains.py",
    "tests/test_frame_composition_retry.py",
    "tests/test_frame_issue_repair.py",
    "tests/test_frame_placement.py",
    "tests/test_frozen_hash_band.py",
    "tests/test_frozen_packet_envelope.py",
    "tests/test_frozen_packet_splice.py",
    "tests/test_hash_tail_calendar.py",
    "tests/test_native_dispatch_path_bound.py",
    "tests/test_parent_field_liveness.py",
    "tests/test_two_region_budget.py",
    "tests/test_witnessed_region.py",
}

BANNED = "ortools"

# An import line carrying this comment runs only in a child process (e.g. a helper submitted to a
# `multiprocessing` spawn pool); the guard skips it. Say why on the same line. It is honoured only
# inside a helper function of a test file: never at module level and never inside a `test_*`
# function, whose body certainly runs in the main process.
CHILD_PRAGMA = "# ortools: child process"


def pragma_lines(tree: ast.Module) -> set[int]:
    """Lines where CHILD_PRAGMA may apply: inside a function that is not (in) a `test_*` function."""
    allowed: set[int] = set()

    def visit(node: ast.AST, in_helper: bool, in_test: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                is_test = in_test or child.name.startswith("test")
                visit(child, in_helper=not is_test, in_test=is_test)
            else:
                if in_helper and isinstance(child, (ast.Import, ast.ImportFrom)):
                    allowed.add(child.lineno)
                visit(child, in_helper, in_test)

    visit(tree, in_helper=False, in_test=False)
    return allowed


def is_banned(module: str) -> bool:
    """An OR-Tools import that loads its native extension (generated `*_pb2` modules do not)."""
    return (module == BANNED or module.startswith(BANNED + ".")) and not module.endswith("_pb2")


def collected_test_files() -> list[Path]:
    """The files `./scripts/test.sh python` collects: tests/test_*.py and the one outside tests/."""
    files = sorted((ROOT / "tests").glob("test_*.py"))
    files.append(ROOT / "solver" / "test_slot_utilization.py")
    return [f for f in files if f.relative_to(ROOT).as_posix() not in ALLOWED_TEST_FILES]


def _is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def module_level_imports(tree: ast.Module, into_functions: bool = False) -> list[tuple[int, str, int]]:
    """(line, module, relative level) for imports executed when the module is imported.

    With `into_functions`, also the imports inside function bodies: used for the test files
    themselves, whose test functions run in the main pytest process.
    """
    found: list[tuple[int, str, int]] = []

    def visit(stmts: list[ast.stmt]) -> None:
        for node in stmts:
            if isinstance(node, ast.Import):
                found.extend((node.lineno, alias.name, 0) for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if all(alias.name.endswith("_pb2") for alias in node.names):
                    # `from ortools.sat import cp_model_pb2`: generated protobuf code only, which
                    # does not load the native extension (checked: no crash next to scheduler_rs).
                    found.extend((node.lineno, f"{base}.{alias.name}", node.level) for alias in node.names)
                    continue
                found.append((node.lineno, base, node.level))
                # `from pkg import sub` may import the submodule pkg.sub.
                found.extend((node.lineno, f"{base}.{alias.name}" if base else alias.name, node.level)
                             for alias in node.names)
            elif isinstance(node, ast.If):
                if not _is_type_checking(node.test):
                    visit(node.body)
                visit(node.orelse)
            elif isinstance(node, ast.Try):
                visit(node.body)
                for handler in node.handlers:
                    visit(handler.body)
                visit(node.orelse)
                visit(node.finalbody)
            elif isinstance(node, (ast.With, ast.For, ast.While)):
                visit(node.body)
                visit(getattr(node, "orelse", []))
            elif isinstance(node, ast.ClassDef):
                visit(node.body)  # class bodies run at import time; method bodies do not
            elif into_functions and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(node.body)

    visit(tree.body)
    return found


def _module_file(parts: list[str], root: Path) -> Path | None:
    base = root.joinpath(*parts)
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def resolve(module: str, level: int, importer: Path) -> list[Path]:
    """Repository files executed by importing `module` from `importer` (packages included)."""
    if level:
        anchor = importer.parent
        for _ in range(level - 1):
            anchor = anchor.parent
        roots = [anchor]
    else:
        roots = SEARCH_ROOTS
    parts = [p for p in module.split(".") if p]
    for root in roots:
        files = []
        found = False
        for i in range(1, len(parts) + 1):
            f = _module_file(parts[:i], root)
            if f is not None:
                files.append(f)
                found = True
            elif not root.joinpath(*parts[:i]).is_dir():  # a directory without __init__.py
                break  # is a namespace package: keep descending
        if found:
            return files
    return []


def ortools_chains() -> list[str]:
    """One line per collected test file whose import closure loads ortools at module level."""
    cache: dict[Path, list[tuple[int, str, int]]] = {}
    problems = []
    for test_file in collected_test_files():
        seen = {test_file}
        stack = [(test_file, [test_file.relative_to(ROOT).as_posix()])]
        hit = None
        while stack and hit is None:
            path, chain = stack.pop()
            if path not in cache:
                try:
                    source = path.read_text()
                    tree = ast.parse(source, filename=str(path))
                    # A test file's function bodies run in this process too; a library
                    # module's function bodies only if called, which the AST cannot tell.
                    lines = source.splitlines()
                    exempt = pragma_lines(tree) if path == test_file else set()
                    cache[path] = [
                        imp
                        for imp in module_level_imports(tree, into_functions=path == test_file)
                        if not (imp[0] in exempt and CHILD_PRAGMA in lines[imp[0] - 1])
                    ]
                except (SyntaxError, UnicodeDecodeError):
                    cache[path] = []
            for line, module, level in cache[path]:
                if not level and is_banned(module):
                    hit = " -> ".join(chain[:-1] + [f"{chain[-1]}:{line}"]) + f" imports {module}"
                    break
                for dep in resolve(module, level, path):
                    if dep not in seen:
                        seen.add(dep)
                        stack.append((dep, chain[:-1] + [f"{chain[-1]}:{line}", dep.relative_to(ROOT).as_posix()]))
        if hit:
            problems.append(hit)
    return problems


def test_no_test_module_imports_ortools_at_collection_time():
    chains = ortools_chains()
    problems = [c for c in chains if c.split(":", 1)[0] not in KNOWN_VIOLATIONS]
    fixed = sorted(KNOWN_VIOLATIONS - {c.split(":", 1)[0] for c in chains})
    assert not fixed, f"No longer import ortools at collection time; remove from KNOWN_VIOLATIONS: {fixed}"
    assert not problems, (
        "These test files load pip OR-Tools in the main pytest process (it segfaults next to "
        "scheduler_rs). Run the test as a *_cases.py "
        "file in a child pytest (see tests/test_count_bounds.py):\n  " + "\n  ".join(problems)
    )


def test_guard_sees_a_direct_and_a_transitive_import(tmp_path, monkeypatch):
    """The walker finds `import ortools` directly and through a module-level import chain."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "model.py").write_text("from ortools.sat.python import cp_model\n")
    (tmp_path / "pkg" / "lazy.py").write_text("def f():\n    import ortools\n")
    (tmp_path / "tests" / "test_direct.py").write_text("import ortools\n")
    (tmp_path / "tests" / "test_chain.py").write_text("from pkg import model\n")
    (tmp_path / "tests" / "test_lazy.py").write_text("import pkg.lazy\n")
    (tmp_path / "tests" / "test_in_body.py").write_text("def test_x():\n    from pkg import model\n")
    (tmp_path / "tests" / "test_pragma.py").write_text(
        "def helper():\n    from pkg import model  # ortools: child process (spawn pool)\n"
    )
    (tmp_path / "tests" / "test_pragma_in_test.py").write_text(
        "def test_x():\n    from pkg import model  # ortools: child process (wrong)\n"
    )
    (tmp_path / "tests" / "test_pragma_top.py").write_text("from pkg import model  # ortools: child process (wrong)\n")
    (tmp_path / "tests" / "test_typing.py").write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import ortools\n")
    (tmp_path / "solver").mkdir()
    (tmp_path / "solver" / "test_slot_utilization.py").write_text("")
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    monkeypatch.setitem(globals(), "SEARCH_ROOTS", [tmp_path, tmp_path / "tests"])
    found = ortools_chains()
    assert any(p.startswith("tests/test_direct.py:1") for p in found), found
    assert any(p.startswith("tests/test_chain.py:1 -> pkg/model.py:1") for p in found), found
    assert any(p.startswith("tests/test_in_body.py:2 -> pkg/model.py:1") for p in found), found
    assert not any(p.startswith("tests/test_pragma.py") for p in found), found
    assert any(p.startswith("tests/test_pragma_in_test.py:2") for p in found), found
    assert any(p.startswith("tests/test_pragma_top.py:1") for p in found), found
    assert not any("test_lazy" in p or "test_typing" in p for p in found), found
