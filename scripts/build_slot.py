#!/usr/bin/env python3
"""Machine-wide named slots for kernel builds (A, B) and CP-SAT solves (S), with a FIFO queue.

Several agents share this machine. At most two of them may build or test kernels at once
(Rust builds, generator runs, test suites: slots A and B) and at most one may run a CP-SAT
solve on an exported model (slot S). This script replaces granting those slots by message:

    scripts/build_slot.py run --slot A|B|S|any-build --who NAME --purpose TEXT --minutes N -- CMD...
    scripts/build_slot.py status          # holders, queue, load, build/solver processes by worktree
    scripts/build_slot.py queue           # the queue only
    scripts/build_slot.py leave --who NAME [--slot SLOT]       # NAME stops waiting (its run exits 75)
    scripts/build_slot.py prioritise NAME [--level N]          # coordinator: NAME goes first (0 clears)

`run` waits its turn, holds the slot exactly while CMD runs, and prints one line when it gets
the slot and one when it releases it (on stderr; CMD's own output is untouched). Its exit
status is CMD's. Run it with `run_in_background` and you are woken when CMD has finished.

How it stays correct under concurrency and crashes
--------------------------------------------------
* A slot is an exclusive `fcntl.flock` on `slot-<X>.lock` in the lock directory. Who holds it
  is written into that file, but the file is only believed while the lock is held: `status`
  probes the lock (a non-blocking shared lock, released at once), so a holder that died is
  free by construction, never "held" because a file says so. The kernel releases the lock when
  the last process holding the descriptor exits, including after `kill -9` or a reboot.
* The descriptor is passed to CMD as well (it is inheritable), so if the `run` wrapper itself
  is killed, CMD keeps the slot until it exits; a background child CMD starts and leaves
  behind keeps it too if it inherits the descriptor. CMD runs in its own process
  group; SIGINT/SIGTERM/SIGHUP to the wrapper are forwarded to that group.
* A waiter is a file `queue/<time>-<pid>.json` that the waiter keeps flock'd. An entry whose
  lock is not held (its waiter died) is ignored and removed by the next reader. Order is
  (priority, descending; then time queued). A waiter takes a free slot only when it is the
  first live entry that wants that slot, so a later `any-build` waiter cannot overtake an
  earlier `A` waiter for A. Two waiters can never both believe they are first for one slot,
  and the slot's flock decides any remaining race (e.g. with a `status` probe).
* Priorities (`prioritise`) are per name, kept in `priorities.json` (atomic rename under a
  mutex), and apply to that name's present and future entries. Only the coordinator sets
  them: workers do not hand slots to each other, they queue.
* Every queue, acquire, release, leave and prioritise is appended to `ledger.jsonl` (one JSON
  object per line, a single O_APPEND write).
* Re-entrant: CMD runs with `PERF_EVAL_BUILD_SLOT=<X>`; a nested `run` asking for the same
  slot (or `any-build` inside A or B) reuses the inherited lock descriptor while the
  enclosing holder is present. A nested run cannot take a different slot while the
  outer slot is held.

Test slots (`scripts/test_slot.py`)
-----------------------------------
`./scripts/test.sh` suites take one of the separate test slots (a different lock directory),
which limit how many suites run at once whoever started them. A build slot does not imply a
test slot and does not take one: a suite run inside a build slot
(`build_slot.py run --slot A ... -- ./scripts/test.sh python`) takes its test slot as well,
always in that order (build slot first, then test slot). `test.sh` never asks for a build
slot, so the two kinds cannot deadlock.

Environment:
    PERF_EVAL_BUILD_LOCK_DIR  lock directory (default ~/.cache/anthropic-perf-eval/build-slots)
    PERF_EVAL_BUILD_POLL      seconds between queue checks while waiting (default 2)
    PERF_EVAL_BUILD_SLOT      set for CMD: the slot it runs under (see "Re-entrant")
    PERF_EVAL_BUILD_SLOT_FD   set for CMD: the inherited lock file descriptor
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

BUILD_SLOTS = ("A", "B")
SOLVER_SLOTS = ("S",)
SLOTS = BUILD_SLOTS + SOLVER_SLOTS
WANTS = {"A": ("A",), "B": ("B",), "S": ("S",), "any-build": BUILD_SLOTS}

# Processes worth showing in `status`: builds, generator runs, solves and test suites.
BUILDER_RE = re.compile(
    r"(^|[\s/])(cargo|maturin|rustc)(\s|$)|generate_ssa_kernel|check_upstream|scripts/test\.sh|reduced_ladder"
    r"|greedy_neighbourhood|cpsat|pytest"
)
SHELL_RE = re.compile(r"^(\S*/)?(ba|z|da)?sh -c ")


def lock_dir() -> str:
    default = os.path.join(os.path.expanduser("~"), ".cache", "anthropic-perf-eval", "build-slots")
    return os.environ.get("PERF_EVAL_BUILD_LOCK_DIR", default)


def poll_seconds() -> float:
    try:
        return max(0.01, float(os.environ.get("PERF_EVAL_BUILD_POLL", "2")))
    except ValueError:
        return 2.0


def _path(*parts: str) -> str:
    return os.path.join(lock_dir(), *parts)


def _ensure_dirs() -> None:
    os.makedirs(_path("queue"), exist_ok=True)


def ledger(event: str, **fields) -> None:
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event, **fields}
    line = (json.dumps(record, sort_keys=True) + "\n").encode()
    fd = os.open(_path("ledger.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def fmt_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"


# --------------------------------------------------------------------------------------------
# Locks
# --------------------------------------------------------------------------------------------


def is_locked(path: str) -> bool:
    """True if some process holds an exclusive flock on `path` (probe; releases at once)."""
    try:
        f = open(path)
    except FileNotFoundError:
        return False
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
        return False


def read_json(path: str) -> dict:
    try:
        with open(path) as f:
            return json.loads(f.read() or "{}")
    except (OSError, ValueError):
        return {}


def try_take(slot: str):
    """Take `slot` without blocking: the open, locked file, or None."""
    f = open(_path(f"slot-{slot}.lock"), "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    return f


def holder(slot: str) -> dict | None:
    """The holder record of `slot`, or None when the slot is free (decided by the lock)."""
    path = _path(f"slot-{slot}.lock")
    if not is_locked(path):
        return None
    return read_json(path) or {"who": "?"}


# --------------------------------------------------------------------------------------------
# Queue
# --------------------------------------------------------------------------------------------


@dataclass
class Entry:
    path: str
    who: str
    slot: str
    purpose: str
    minutes: float
    pid: int
    queued: float
    seq: int


def priorities() -> dict[str, int]:
    data = read_json(_path("priorities.json"))
    return {str(k): int(v) for k, v in data.items() if isinstance(v, int)}


def live_entries() -> list[Entry]:
    """Queue entries whose waiter is alive (holds the entry's lock); removes dead ones."""
    out = []
    try:
        names = sorted(os.listdir(_path("queue")))
    except FileNotFoundError:
        return out
    for name in names:
        if name.endswith(".leave") and name[: -len(".leave")] not in names:
            try:
                os.unlink(_path("queue", name))  # the waiter it was for has gone
            except FileNotFoundError:
                pass
        if not name.endswith(".json"):
            continue
        path = _path("queue", name)
        if not is_locked(path):
            # Dead waiter, or one that has not locked its file yet (it locks before writing,
            # so an unlocked file with content is dead). Remove only files with content.
            if read_json(path):
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
            continue
        d = read_json(path)
        if not d:
            continue
        out.append(
            Entry(
                path=path,
                who=d["who"],
                slot=d["slot"],
                purpose=d.get("purpose", ""),
                minutes=d.get("minutes", 0),
                pid=d.get("pid", 0),
                queued=d.get("queued", 0.0),
                seq=d.get("seq", 0),
            )
        )
    return out


def ordered(entries: list[Entry], prio: dict[str, int]) -> list[Entry]:
    return sorted(entries, key=lambda e: (-prio.get(e.who, 0), e.seq, e.path))


def first_for(slot: str, entries: list[Entry], prio: dict[str, int]) -> Entry | None:
    """The live entry that gets `slot` next: the first, in queue order, that wants it."""
    for e in ordered(entries, prio):
        if slot in WANTS[e.slot]:
            return e
    return None


@contextmanager
def queue_lock():
    """Serialize queue insertion, priority changes, cancellation, and slot selection."""
    with open(_path("queue.lock"), "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def queue_snapshot() -> tuple[list[Entry], dict[str, int]]:
    if not os.path.isdir(_path("queue")):
        return [], {}
    with queue_lock():
        return live_entries(), priorities()


def enqueue(who: str, slot: str, purpose: str, minutes: float):
    """Create and lock this process's queue entry; return (open locked file, path)."""
    seq = time.monotonic_ns()
    path = _path("queue", f"{seq:020d}-{os.getpid()}.json")
    f = open(path, "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    record = {
        "who": who,
        "slot": slot,
        "purpose": purpose,
        "minutes": minutes,
        "pid": os.getpid(),
        "queued": time.time(),
        "seq": seq,
    }
    f.write(json.dumps(record))
    f.flush()
    return f, path


def dequeue(f, path: str) -> None:
    for p in (path, path + ".leave"):
        try:
            os.unlink(p)
        except FileNotFoundError:
            pass
    f.close()


# --------------------------------------------------------------------------------------------
# run
# --------------------------------------------------------------------------------------------


def _say(msg: str) -> None:
    print(f"build_slot: {msg}", file=sys.stderr, flush=True)


def wait_for_slot(who: str, want: str, purpose: str, minutes: float):
    """Queue, wait for our turn, take a slot; return (slot name, locked file, seconds waited)."""
    with queue_lock():
        qf, qpath = enqueue(who, want, purpose, minutes)
    start = time.time()
    ledger("queue", who=who, slot=want, purpose=purpose, minutes=minutes, pid=os.getpid())
    announced = False
    me = os.path.basename(qpath)

    def _leave(signum, _frame):
        dequeue(qf, qpath)
        ledger("leave", who=who, slot=want, pid=os.getpid(), signal=signum)
        _say(f"left the queue for {want} (signal {signum})")
        sys.exit(128 + signum)

    old = {s: signal.signal(s, _leave) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    try:
        while True:
            with queue_lock():
                if os.path.exists(qpath + ".leave"):
                    dequeue(qf, qpath)
                    ledger("leave", who=who, slot=want, pid=os.getpid(), by="leave")
                    _say(f"left the queue for {want} (build_slot.py leave)")
                    sys.exit(75)
                entries = live_entries()
                prio = priorities()
                for slot in WANTS[want]:
                    first = first_for(slot, entries, prio)
                    if first is None or os.path.basename(first.path) != me:
                        continue
                    f = try_take(slot)
                    if f is not None:
                        dequeue(qf, qpath)
                        return slot, f, time.time() - start
            if not announced:
                ahead = []
                for e in ordered(entries, prio):
                    if os.path.basename(e.path) == me:
                        break
                    ahead.append(f"{e.who}({e.slot})")
                held = ", ".join(f"{s}={(holder(s) or {}).get('who', 'free')}" for s in WANTS[want])
                _say(f"waiting for {want} ({held}; ahead in queue: {', '.join(ahead) or 'none'})")
                announced = True
            time.sleep(poll_seconds())
    finally:
        for s, h in old.items():
            signal.signal(s, h)


def inherited_slot_fd(slot: str) -> int | None:
    """Return the descriptor for the current lock directory if CMD inherited it."""
    path = _path(f"slot-{slot}.lock")
    try:
        fd = int(os.environ.get("PERF_EVAL_BUILD_SLOT_FD", ""))
        if os.path.samestat(os.fstat(fd), os.stat(path)):
            return fd
    except (OSError, ValueError, OverflowError):
        pass
    return None


def slot_holder_is_ancestor(slot: str) -> bool:
    """Find an outer slot command when an intermediate program closed its descriptor."""
    if not os.path.isdir(_path("queue")):
        return False
    with queue_lock():
        record = holder(slot)
    if not record:
        return False
    holder_pids = (record.get("pid"), record.get("child"))
    parents = {p["pid"]: p["ppid"] for p in processes()}
    pid = os.getpid()
    while pid > 1:
        if pid in holder_pids:
            return True
        pid = parents.get(pid, 0)
    return False


def cmd_run(args) -> int:
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        print("build_slot.py run: no command after --", file=sys.stderr)
        return 2
    held = os.environ.get("PERF_EVAL_BUILD_SLOT")
    if held in SLOTS:
        fd = inherited_slot_fd(held)
        enclosing_holder = slot_holder_is_ancestor(held)
        if fd is not None:
            if not enclosing_holder:
                _say(f"cannot reuse slot {held} without its enclosing holder")
                return 2
            if held not in WANTS[args.slot]:
                _say(f"cannot take {args.slot} inside slot {held}")
                return 2
            try:
                # Reapply the flock on the inherited description. A separate open of the
                # same inode cannot acquire it while the enclosing command holds it.
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                _say(f"cannot verify the inherited lock for slot {held}")
                return 2
            try:
                code = subprocess.call(command, pass_fds=(fd,))
                return 128 - code if code < 0 else code
            except OSError as e:
                _say(f"cannot run {command[0]!r}: {e}")
                return 127
        if enclosing_holder:
            _say(f"an enclosing command holds slot {held}, but its descriptor was closed")
            return 2
    _ensure_dirs()
    slot, f, waited = wait_for_slot(args.who, args.slot, args.purpose, args.minutes)
    env = dict(os.environ, PERF_EVAL_BUILD_SLOT=slot, PERF_EVAL_BUILD_SLOT_FD=str(f.fileno()))
    acquired = time.time()
    record = {
        "who": args.who,
        "slot": slot,
        "purpose": args.purpose,
        "minutes": args.minutes,
        "pid": os.getpid(),
        "child": None,
        "since": acquired,
        "cwd": os.getcwd(),
        "cmd": shlex.join(command),
    }

    def _write(rec):
        with queue_lock():
            f.seek(0)
            f.truncate()
            f.write(json.dumps(rec))
            f.flush()

    _write(record)
    proc: subprocess.Popen[bytes] | None = None
    pending_signals: list[int] = []

    def _forward(signum, _frame):
        if proc is None:
            pending_signals.append(signum)
            return
        try:
            os.killpg(proc.pid, signum)
        except ProcessLookupError:
            pass

    old = {s: signal.signal(s, _forward) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    try:
        try:
            proc = subprocess.Popen(command, env=env, pass_fds=(f.fileno(),), start_new_session=True)
        except OSError as e:
            _say(f"{slot} released by {args.who}: cannot run {command[0]!r}: {e}")
            ledger("release", who=args.who, slot=slot, exit=127, held_s=0, error=str(e))
            return 127
        for signum in pending_signals:
            _forward(signum, None)
        record["child"] = proc.pid
        _write(record)
        _say(
            f"{slot} acquired by {args.who} after {fmt_age(waited)} wait "
            f"(expect {args.minutes:g}m: {args.purpose}) pid {proc.pid}"
        )
        ledger(
            "acquire", who=args.who, slot=slot, purpose=args.purpose, minutes=args.minutes, waited_s=round(waited, 1),
            pid=os.getpid(), child=proc.pid, cmd=record["cmd"], cwd=record["cwd"],
        )  # fmt: skip
        code = proc.wait()
    finally:
        # Any inherited copy still holds the lock while its process is alive.
        f.close()
        for s, handler in old.items():
            signal.signal(s, handler)
    if code < 0:
        code = 128 - code
    held_s = time.time() - acquired
    _say(f"{slot} released by {args.who} after {fmt_age(held_s)}, exit {code}")
    ledger("release", who=args.who, slot=slot, exit=code, held_s=round(held_s, 1))
    return code


# --------------------------------------------------------------------------------------------
# status / queue
# --------------------------------------------------------------------------------------------


def _worktree_name(path: str | None) -> str:
    if not path:
        return "?"
    home_wt = os.path.join(os.path.expanduser("~"), "src", "ape-wt") + os.sep
    if path.startswith(home_wt):
        return path[len(home_wt) :].split(os.sep)[0]
    return path


def processes() -> list[dict]:
    """Every process: pid, ppid, elapsed (ps etime), command."""
    try:
        out = subprocess.run(
            ["ps", "-Ao", "pid=,ppid=,etime=,command="], capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    procs = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit():
            procs.append({"pid": int(parts[0]), "ppid": int(parts[1]), "etime": parts[2], "cmd": parts[3]})
    return procs


def cwds(pids: list[int]) -> dict[int, str]:
    if not pids:
        return {}
    try:
        out = subprocess.run(
            ["lsof", "-a", "-d", "cwd", "-Fpn", "-p", ",".join(map(str, pids))],
            capture_output=True,
            text=True,
        ).stdout
    except OSError:
        return {}
    result, pid = {}, None
    for line in out.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            result[pid] = line[1:]
    return result


def builders(procs: list[dict], holder_pids: dict[int, str]) -> list[dict]:
    """Top-most build/solve/test processes (one per tree), each with the slot it runs under."""
    by_pid = {p["pid"]: p for p in procs}
    me = os.getpid()

    def ancestors(p):
        seen = set()
        q = by_pid.get(p["ppid"])
        while q and q["pid"] not in seen:
            seen.add(q["pid"])
            yield q
            q = by_pid.get(q["ppid"])

    def matches(p):
        return bool(BUILDER_RE.search(p["cmd"])) and "build_slot.py" not in p["cmd"] and p["pid"] != me

    children: dict[int, list[dict]] = {}
    for p in procs:
        children.setdefault(p["ppid"], []).append(p)

    def shown(p):
        """A shell wrapper (`zsh -c ...`) is shown as the first build command below it."""
        if not SHELL_RE.match(p["cmd"]):
            return p["cmd"]
        todo = list(children.get(p["pid"], []))
        while todo:
            q = todo.pop(0)
            if matches(q) and not SHELL_RE.match(q["cmd"]):
                return q["cmd"]
            todo += children.get(q["pid"], [])
        return p["cmd"]

    tops: list[dict[str, Any]] = []
    for p in procs:
        if not matches(p):
            continue
        anc = list(ancestors(p))
        if any(matches(a) for a in anc):
            continue
        slot = holder_pids.get(p["pid"]) or next((holder_pids[a["pid"]] for a in anc if a["pid"] in holder_pids), None)
        tops.append({**p, "cmd": shown(p), "slot": slot})
    where = cwds([int(p["pid"]) for p in tops])
    for p in tops:
        p["wt"] = _worktree_name(where.get(p["pid"]))
    return tops


def _queue_lines(entries: list[Entry], prio: dict[str, int]) -> list[str]:
    now = time.time()
    lines = []
    for want in ("A", "B", "any-build", "S"):
        waiting = [e for e in ordered(entries, prio) if e.slot == want]
        if waiting:
            parts = [
                f"{e.who}{'*' + str(prio[e.who]) if prio.get(e.who) else ''} ({fmt_age(now - e.queued)})"
                for e in waiting
            ]
            lines.append(f"queue {want} <- " + ", ".join(parts))
    return lines


def status_data(with_procs: bool = True) -> dict:
    slots = {s: holder(s) for s in SLOTS}
    entries, prio = queue_snapshot()
    data = {"slots": slots, "queue": [e.__dict__ for e in ordered(entries, prio)], "priorities": prio}
    if with_procs:
        holder_pids = {}
        for s, h in slots.items():
            for k in ("pid", "child"):
                if h and isinstance(h.get(k), int):
                    holder_pids[h[k]] = s
        data["builders"] = builders(processes(), holder_pids)
    load = os.getloadavg()
    data["load"] = {"1m": round(load[0], 1), "5m": round(load[1], 1), "cores": os.cpu_count()}
    return data


def render_status(data: dict) -> list[str]:
    now = time.time()
    lines = []
    for s in SLOTS:
        h = data["slots"][s]
        if not h:
            lines.append(f"{s}  free")
            continue
        since = h.get("since") or now
        age = (now - since) / 60
        over = " OVERRUN" if h.get("minutes") and age > h["minutes"] else ""
        lines.append(
            f"{s}  {h.get('who', '?')}  {fmt_age(now - since)}/{h.get('minutes', '?')}m{over}  "
            f"since {time.strftime('%H:%M', time.localtime(since))}  pid {h.get('child') or h.get('pid')}  "
            f"wt {_worktree_name(h.get('cwd'))}  {h.get('purpose', '')}"
        )
    entries = [Entry(**e) for e in data["queue"]]
    lines += _queue_lines(entries, data["priorities"]) or ["queue empty"]
    for b in data.get("builders", []):
        tag = f"under {b['slot']}" if b["slot"] else "NO SLOT"
        cmd = b["cmd"] if len(b["cmd"]) <= 70 else b["cmd"][:67] + "..."
        lines.append(f"proc {b['pid']} {b['etime']} wt {b['wt']} {tag}: {cmd}")
    idle = [s for s in SLOTS if data["slots"][s] and not any(b["slot"] == s for b in data.get("builders", []))]
    if "builders" in data and idle:
        lines.append("held, no build/solve process seen: " + ", ".join(idle))
    ld = data["load"]
    lines.append(f"load {ld['1m']} / {ld['5m']} (1m/5m), {ld['cores']} cores")
    return lines


def cmd_status(args) -> int:
    data = status_data(with_procs=not args.no_procs)
    if args.json:
        print(json.dumps(data, indent=1, sort_keys=True, default=str))
    else:
        print("\n".join(render_status(data)))
    return 0


def cmd_queue(args) -> int:
    entries, prio = queue_snapshot()
    print("\n".join(_queue_lines(entries, prio) or ["queue empty"]))
    return 0


def cmd_leave(args) -> int:
    # A marker the waiter polls, not a signal: a signal could reach a waiter that has just
    # taken its slot, and the wrapper would forward it to the running command.
    n = 0
    if os.path.isdir(_path("queue")):
        with queue_lock():
            for e in live_entries():
                if e.who == args.who and (args.slot is None or e.slot == args.slot):
                    open(e.path + ".leave", "w").close()
                    n += 1
    print(f"build_slot: {n} waiting entr{'y' if n == 1 else 'ies'} of {args.who} asked to leave")
    return 0 if n else 1


def cmd_prioritise(args) -> int:
    _ensure_dirs()
    with queue_lock():
        prio = priorities()
        if args.level:
            prio[args.who] = args.level
        else:
            prio.pop(args.who, None)
        tmp = _path(f"priorities.json.{os.getpid()}")
        with open(tmp, "w") as f:
            json.dump(prio, f, sort_keys=True)
        os.replace(tmp, _path("priorities.json"))
    ledger("prioritise", who=args.who, level=args.level)
    print(f"build_slot: priority of {args.who} = {args.level}")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="build_slot.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="wait for a slot, run CMD holding it")
    r.add_argument("--slot", required=True, choices=sorted(WANTS))
    r.add_argument("--who", required=True, help="your agent name")
    r.add_argument("--purpose", required=True, help="what the command does, shown in status")
    r.add_argument("--minutes", required=True, type=float, help="expected minutes, shown in status")
    r.add_argument("command", nargs=argparse.REMAINDER, help="-- CMD [ARGS...]")
    r.set_defaults(func=cmd_run)
    s = sub.add_parser("status", help="holders, queue, load, build processes")
    s.add_argument("--json", action="store_true")
    s.add_argument("--no-procs", action="store_true", help="skip the process scan")
    s.set_defaults(func=cmd_status)
    q = sub.add_parser("queue", help="the queue only")
    q.set_defaults(func=cmd_queue)
    lv = sub.add_parser("leave", help="drop a name's waiting entries")
    lv.add_argument("--who", required=True)
    lv.add_argument("--slot", choices=sorted(WANTS))
    lv.set_defaults(func=cmd_leave)
    pr = sub.add_parser("prioritise", help="coordinator: serve NAME first (level 0 clears)")
    pr.add_argument("who")
    pr.add_argument("--level", type=int, default=1)
    pr.set_defaults(func=cmd_prioritise)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
