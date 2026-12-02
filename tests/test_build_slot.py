"""Tests for scripts/build_slot.py (machine-wide build/solver slots with a FIFO queue).

Pure Python, no Rust extension: every holder is a small `python -c` child of the real script
(run as a subprocess against a temporary lock directory), and every wait is a bounded poll.
"""

import importlib.util
import json
import os
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "build_slot.py")
WAIT = 30

_spec = importlib.util.spec_from_file_location("build_slot", SCRIPT)
assert _spec is not None and _spec.loader is not None
bs = importlib.util.module_from_spec(_spec)
sys.modules["build_slot"] = bs  # dataclasses look the module up
_spec.loader.exec_module(bs)


def _env(lock_dir):
    env = dict(os.environ, PERF_EVAL_BUILD_LOCK_DIR=str(lock_dir), PERF_EVAL_BUILD_POLL="0.05")
    env.pop("PERF_EVAL_BUILD_SLOT", None)
    env.pop("PERF_EVAL_BUILD_SLOT_FD", None)
    return env


def _poll(condition, what):
    deadline = time.time() + WAIT
    while not condition():
        if time.time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


def _cli(lock_dir, *args):
    return subprocess.run(
        [sys.executable, SCRIPT, *args], env=_env(lock_dir), capture_output=True, text=True, timeout=WAIT
    )


class Job:
    """`build_slot.py run` around a child that writes its pid to `started`, then waits for `release`."""

    def __init__(self, tmp_path, name, slot, lock_dir, exit_code=0):
        self.started = tmp_path / f"{name}.started"
        self.release = tmp_path / f"{name}.release"
        self.log = tmp_path / f"{name}.stderr"
        code = (
            "import os, sys, time, pathlib; "
            f"pathlib.Path({str(self.started)!r}).write_text(str(os.getpid()) + ' ' + os.environ['PERF_EVAL_BUILD_SLOT']); "
            f"r = pathlib.Path({str(self.release)!r})\n"
            "while not r.exists(): time.sleep(0.02)\n"
            f"sys.exit({exit_code})"
        )
        with open(self.log, "w") as log:
            self.proc = subprocess.Popen(
                [sys.executable, SCRIPT, "run", "--slot", slot, "--who", name, "--purpose", f"test {name}",
                 "--minutes", "1", "--", sys.executable, "-c", code],
                env=_env(lock_dir), stderr=log,
            )  # fmt: skip

    def running(self):
        return self.started.exists()

    def slot(self):
        return self.started.read_text().split()[1]

    def child_pid(self):
        return int(self.started.read_text().split()[0])

    def stderr(self):
        return self.log.read_text()

    def finish(self):
        self.release.write_text("")
        return self.proc.wait(timeout=WAIT)


def _queued(lock_dir, n):
    return lambda: len([f for f in os.listdir(os.path.join(lock_dir, "queue")) if f.endswith(".json")]) == n


def test_slot_is_exclusive_and_released(tmp_path):
    lock = tmp_path / "locks"
    a = Job(tmp_path, "w1", "A", lock)
    _poll(a.running, "w1 to start")
    out = _cli(lock, "status", "--no-procs").stdout
    assert out.splitlines()[0].startswith("A  w1  ")
    assert "B  free" in out and "S  free" in out
    b = Job(tmp_path, "w2", "A", lock)
    _poll(lambda: "waiting for A" in b.stderr(), "w2 to queue")
    assert not b.running()
    assert a.finish() == 0
    _poll(b.running, "w2 to get A after w1")
    assert b.finish() == 0
    assert "A acquired by w1" in a.stderr() and "A released by w1" in a.stderr()
    assert "A  free" in _cli(lock, "status", "--no-procs").stdout
    events = [json.loads(line) for line in (lock / "ledger.jsonl").read_text().splitlines()]
    assert [(e["event"], e["who"]) for e in events if e["event"] in ("acquire", "release")] == [
        ("acquire", "w1"),
        ("release", "w1"),
        ("acquire", "w2"),
        ("release", "w2"),
    ]


def test_fifo_and_priority(tmp_path):
    lock = tmp_path / "locks"
    holder = Job(tmp_path, "h", "A", lock)
    _poll(holder.running, "holder")
    first = Job(tmp_path, "first", "A", lock)
    _poll(_queued(lock, 1), "first queued")
    second = Job(tmp_path, "second", "A", lock)
    third = Job(tmp_path, "third", "A", lock)
    _poll(_queued(lock, 3), "three queued")
    assert _cli(lock, "queue").stdout.strip().startswith("queue A <- first")
    assert _cli(lock, "prioritise", "third").returncode == 0
    assert _cli(lock, "queue").stdout.strip().startswith("queue A <- third*1")
    holder.finish()
    _poll(third.running, "prioritised waiter first")
    assert not first.running() and not second.running()
    third.finish()
    _poll(first.running, "then FIFO: first")
    assert not second.running()
    first.finish()
    _poll(second.running, "then second")
    second.finish()


def test_any_build_takes_the_free_build_slot_and_respects_order(tmp_path):
    lock = tmp_path / "locks"
    a = Job(tmp_path, "a", "A", lock)
    _poll(a.running, "a")
    anyb = Job(tmp_path, "anyb", "any-build", lock)
    _poll(anyb.running, "any-build to take B")
    assert anyb.slot() == "B"
    # Queue: an any-build waiter, then an A waiter. When A frees, the earlier any-build gets it.
    early = Job(tmp_path, "early", "any-build", lock)
    _poll(_queued(lock, 1), "early queued")
    late = Job(tmp_path, "late", "A", lock)
    _poll(_queued(lock, 2), "late queued")
    a.finish()
    _poll(early.running, "earlier any-build waiter gets A")
    assert early.slot() == "A" and not late.running()
    # S is separate from the build slots.
    s = Job(tmp_path, "s", "S", lock)
    _poll(s.running, "S is free while A and B are held")
    for j in (anyb, early, late, s):
        j.finish()


def test_slot_survives_wrapper_kill_and_frees_with_command(tmp_path):
    lock = tmp_path / "locks"
    a = Job(tmp_path, "a", "A", lock)
    _poll(a.running, "a")
    a.proc.send_signal(signal.SIGKILL)
    a.proc.wait(timeout=WAIT)
    # The command still runs and still holds the descriptor: the slot stays held.
    assert _cli(lock, "status", "--no-procs").stdout.startswith("A  a  ")
    os.kill(a.child_pid(), signal.SIGKILL)
    _poll(lambda: "A  free" in _cli(lock, "status", "--no-procs").stdout, "slot freed by the kernel")


def test_dead_queue_entry_is_ignored(tmp_path):
    lock = tmp_path / "locks"
    (lock / "queue").mkdir(parents=True)
    stale = lock / "queue" / "00000000000000000001-99999.json"
    stale.write_text(json.dumps({"who": "ghost", "slot": "A", "seq": 1, "queued": 0, "pid": 99999}))
    a = Job(tmp_path, "a", "A", lock)
    _poll(a.running, "a not blocked by a dead waiter")
    assert not stale.exists()
    a.finish()


def test_leave_and_exit_status(tmp_path):
    lock = tmp_path / "locks"
    a = Job(tmp_path, "a", "A", lock, exit_code=3)
    _poll(a.running, "a")
    b = Job(tmp_path, "b", "A", lock)
    _poll(_queued(lock, 1), "b queued")
    assert _cli(lock, "leave", "--who", "b").returncode == 0
    assert b.proc.wait(timeout=WAIT) == 75 and not b.running()
    assert a.finish() == 3
    assert "exit 3" in a.stderr()


def test_nested_run_is_reentrant(tmp_path):
    lock = tmp_path / "locks"
    inner = [sys.executable, SCRIPT, "run", "--slot", "any-build", "--who", "x", "--purpose", "p", "--minutes", "1"]
    cmd = [*inner, "--", sys.executable, "-c", "import os; print(os.environ['PERF_EVAL_BUILD_SLOT'])"]
    outer = [sys.executable, SCRIPT, "run", "--slot", "B", "--who", "x", "--purpose", "p", "--minutes", "1", "--", *cmd]
    r = subprocess.run(outer, env=_env(lock), capture_output=True, text=True, timeout=WAIT)
    assert r.returncode == 0 and r.stdout.strip() == "B"


def test_first_for_order():
    def e(who, slot, seq):
        return bs.Entry(path=f"/q/{seq}", who=who, slot=slot, purpose="", minutes=1, pid=1, queued=0, seq=seq)

    entries = [e("x", "A", 1), e("y", "any-build", 2), e("z", "B", 3), e("s", "S", 4)]
    assert bs.first_for("A", entries, {}).who == "x"
    assert bs.first_for("B", entries, {}).who == "y"
    assert bs.first_for("B", entries, {"z": 2}).who == "z"
    assert bs.first_for("S", entries, {}).who == "s"
    assert bs.first_for("S", entries[:3], {}) is None


def test_builders_marks_unslotted_and_collapses_trees():
    procs = [
        {"pid": 10, "ppid": 1, "etime": "01:00", "cmd": "python scripts/build_slot.py run --slot A -- cargo build"},
        {"pid": 11, "ppid": 10, "etime": "01:00", "cmd": "cargo build --release"},
        {"pid": 12, "ppid": 11, "etime": "00:30", "cmd": "/x/rustc --crate-name scheduler_rs"},
        {"pid": 20, "ppid": 1, "etime": "02:00", "cmd": "uv run generate_ssa_kernel.py --rounds 2"},
        {"pid": 30, "ppid": 1, "etime": "02:00", "cmd": "vim notes"},
    ]
    got = {b["pid"]: b["slot"] for b in bs.builders(procs, {10: "A", 11: "A"})}
    assert got == {11: "A", 20: None}


def test_slot_environment_alone_cannot_bypass_queue(tmp_path):
    lock = tmp_path / "locks"
    holder = Job(tmp_path, "holder", "A", lock)
    _poll(holder.running, "holder")
    env = dict(_env(lock), PERF_EVAL_BUILD_SLOT="A")
    cmd = [sys.executable, SCRIPT, "run", "--slot", "A", "--who", "stale", "--purpose", "p", "--minutes", "1"]
    with subprocess.Popen([*cmd, "--", sys.executable, "-c", "pass"], env=env) as waiter:
        try:
            _poll(_queued(lock, 1), "stale holder metadata to queue")
            assert waiter.poll() is None
        finally:
            holder.finish()
        assert waiter.wait(timeout=WAIT) == 0


def test_nested_run_cannot_take_a_different_slot(tmp_path):
    lock = tmp_path / "locks"
    inner = [sys.executable, SCRIPT, "run", "--slot", "S", "--who", "x", "--purpose", "p", "--minutes", "1"]
    outer = [sys.executable, SCRIPT, "run", "--slot", "A", "--who", "x", "--purpose", "p", "--minutes", "1"]
    result = subprocess.run(
        [*outer, "--", *inner, "--", sys.executable, "-c", "pass"],
        env=_env(lock),
        capture_output=True,
        text=True,
        timeout=WAIT,
    )
    assert result.returncode == 2
    assert "cannot take S inside slot A" in result.stderr


def test_wrapper_forwards_termination_and_releases_slot(tmp_path):
    lock = tmp_path / "locks"
    holder = Job(tmp_path, "holder", "A", lock)
    _poll(holder.running, "holder")
    holder.proc.send_signal(signal.SIGTERM)
    assert holder.proc.wait(timeout=WAIT) == 128 + signal.SIGTERM
    assert "A  free" in _cli(lock, "status", "--no-procs").stdout


def test_separate_descriptor_cannot_reuse_a_held_slot(tmp_path):
    lock = tmp_path / "locks"
    holder = Job(tmp_path, "holder", "A", lock)
    _poll(holder.running, "holder")
    cmd = [sys.executable, SCRIPT, "run", "--slot", "A", "--who", "stale", "--purpose", "p", "--minutes", "1"]
    with open(lock / "slot-A.lock", "r+") as independent:
        fd = independent.fileno()
        env = dict(_env(lock), PERF_EVAL_BUILD_SLOT="A", PERF_EVAL_BUILD_SLOT_FD=str(fd))
        try:
            result = subprocess.run(
                [*cmd, "--", sys.executable, "-c", "pass"], env=env, pass_fds=(fd,), capture_output=True, timeout=WAIT
            )
            assert result.returncode == 2
            assert b"without its enclosing holder" in result.stderr
        finally:
            holder.finish()


def test_unrelated_descriptor_does_not_take_over_a_released_slot(tmp_path, monkeypatch):
    (tmp_path / "queue").mkdir()
    path = tmp_path / "slot-A.lock"
    original_probe = bs.is_locked
    with open(path, "w") as owner, open(path, "r+") as unrelated:
        bs.fcntl.flock(owner, bs.fcntl.LOCK_EX)
        monkeypatch.setenv("PERF_EVAL_BUILD_LOCK_DIR", str(tmp_path))
        monkeypatch.setenv("PERF_EVAL_BUILD_SLOT", "A")
        monkeypatch.setenv("PERF_EVAL_BUILD_SLOT_FD", str(unrelated.fileno()))

        def release_after_probe(slot_path):
            locked = original_probe(slot_path)
            owner.close()
            return locked

        monkeypatch.setattr(bs, "is_locked", release_after_probe)
        assert (
            bs.main(
                [
                    "run",
                    "--slot",
                    "A",
                    "--who",
                    "x",
                    "--purpose",
                    "p",
                    "--minutes",
                    "1",
                    "--",
                    sys.executable,
                    "-c",
                    "pass",
                ]
            )
            == 2
        )
        assert not original_probe(path)


def test_nested_run_rejects_a_separately_opened_descriptor(tmp_path):
    lock = tmp_path / "locks"
    inner = [
        sys.executable,
        SCRIPT,
        "run",
        "--slot",
        "A",
        "--who",
        "x",
        "--purpose",
        "p",
        "--minutes",
        "1",
        "--",
        sys.executable,
        "-c",
        "pass",
    ]
    outer = [sys.executable, SCRIPT, "run", "--slot", "A", "--who", "x", "--purpose", "p", "--minutes", "1"]
    launch = """
import os
import subprocess
import sys

with open(sys.argv[1], "r+") as unrelated:
    fd = unrelated.fileno()
    env = dict(os.environ, PERF_EVAL_BUILD_SLOT_FD=str(fd))
    sys.exit(subprocess.call(sys.argv[2:], env=env, pass_fds=(fd,)))
"""
    result = subprocess.run(
        [*outer, "--", sys.executable, "-c", launch, str(lock / "slot-A.lock"), *inner],
        env=_env(lock),
        capture_output=True,
        text=True,
        timeout=WAIT,
    )
    assert result.returncode == 2
    assert "cannot verify the inherited lock for slot A" in result.stderr
