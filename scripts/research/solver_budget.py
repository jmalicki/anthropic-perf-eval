"""Completion and display for deterministic CP-SAT experiment budgets."""


def budget_stop(status, used, budget, elapsed, backstop):
    """Classify the stop using the solver response and the actual configured limits."""
    if status in ("OPTIMAL", "INFEASIBLE"):
        return "proof"
    if status == "MODEL_INVALID":
        return "invalid model"
    # A worker batch can overshoot both limits before CP-SAT reports its work.
    if elapsed >= backstop:
        return "wall-clock backstop"
    if used >= budget:
        return "dtime"
    return "early stop"


def run_status(run):
    """Display incomplete runs with the consumed deterministic time."""
    status = run.get("status", "")
    if run.get("complete") is False:
        return f"{status} (incomplete at {run['dtime_used']} dtime: {run['stopped_on']})"
    return status
