"""Diagnostics for comparing CP-SAT formulations."""

from .alignment import compare_aligned_models
from .clock_lags import ClockLag, project_bounded_lags
from .domains import compare_domains
from .profile import Comparison, compare_models
from .proof import compare_proof_effort
from .suites import Probe, SuiteResult, run_suite
from .window_cover import WindowCover, add_unit_window_cover
from .witness import probe_value

__all__ = [
    "ClockLag",
    "Comparison",
    "Probe",
    "SuiteResult",
    "WindowCover",
    "add_unit_window_cover",
    "compare_aligned_models",
    "compare_domains",
    "compare_models",
    "compare_proof_effort",
    "probe_value",
    "project_bounded_lags",
    "run_suite",
]
