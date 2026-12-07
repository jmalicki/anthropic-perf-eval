"""Diagnostics for comparing CP-SAT formulations."""

from .alignment import compare_aligned_models
from .boolean_lp import (
    BooleanLp,
    BooleanLpBoundProof,
    build_boolean_lp,
    check_boolean_lp_bound,
    check_boolean_lp_point,
    diagnose_boolean_lp,
    explain_boolean_lp_bound,
)
from .boolean_separator import (
    BooleanSeparatorAudit,
    BooleanSeparatorProjection,
    BooleanSeparatorRow,
    audit_boolean_separator,
    project_boolean_separator,
)
from .case_floor import apply_case_issue_floor, apply_choice_resource_span, case_issue_floor, choice_resource_span
from .choice_readiness import ReadinessGroup, factor_choice_readiness
from .choice_windows import choice_window_bound
from .clock_lags import ClockLag, project_bounded_lags
from .count_envelope import CountBound, count_bound_envelope
from .domains import compare_domains
from .endpoint_windows import diagnose_endpoint_windows, replay_endpoint_certificate
from .issue_hint import HintPreparation, prepare_issue_hint
from .linear_aggregation import LinearAggregation, LinearRowSide, add_linear_aggregation
from .optional_lags import OptionalWindow, find_optional_windows
from .priority_hint import PriorityHint, prepare_priority_hint
from .profile import Comparison, compare_models
from .proof import compare_proof_effort
from .resource_lags import (
    ResourceLagDiscovery,
    ResourceLagStep,
    ResourceLagWitness,
    discover_resource_lags,
    replay_resource_lags,
    resource_lag_bound,
)
from .resource_prices import UnitWindowPrice, price_unit_window
from .suites import Probe, SuiteResult, run_suite
from .unit_alternatives import UnitAlternative, UnitAlternativeModel, build_unit_alternatives
from .weighted_work import ActivationCharge, ActivationImplication, WeightedResourceWork, weighted_resource_work
from .window_cover import WindowCover, add_unit_window_cover
from .window_screen import OptionalWindowScreen, screen_optional_windows
from .witness import probe_value

__all__ = [
    "ActivationCharge",
    "ActivationImplication",
    "BooleanLp",
    "BooleanLpBoundProof",
    "BooleanSeparatorAudit",
    "BooleanSeparatorProjection",
    "BooleanSeparatorRow",
    "ClockLag",
    "Comparison",
    "CountBound",
    "HintPreparation",
    "LinearAggregation",
    "LinearRowSide",
    "OptionalWindow",
    "OptionalWindowScreen",
    "PriorityHint",
    "Probe",
    "ReadinessGroup",
    "ResourceLagDiscovery",
    "ResourceLagStep",
    "ResourceLagWitness",
    "SuiteResult",
    "UnitAlternative",
    "UnitAlternativeModel",
    "UnitWindowPrice",
    "WeightedResourceWork",
    "WindowCover",
    "add_linear_aggregation",
    "add_unit_window_cover",
    "apply_case_issue_floor",
    "apply_choice_resource_span",
    "audit_boolean_separator",
    "build_boolean_lp",
    "build_unit_alternatives",
    "case_issue_floor",
    "check_boolean_lp_bound",
    "check_boolean_lp_point",
    "choice_resource_span",
    "choice_window_bound",
    "compare_aligned_models",
    "compare_domains",
    "compare_models",
    "compare_proof_effort",
    "count_bound_envelope",
    "diagnose_boolean_lp",
    "diagnose_endpoint_windows",
    "discover_resource_lags",
    "explain_boolean_lp_bound",
    "factor_choice_readiness",
    "find_optional_windows",
    "prepare_issue_hint",
    "prepare_priority_hint",
    "price_unit_window",
    "probe_value",
    "project_boolean_separator",
    "project_bounded_lags",
    "replay_endpoint_certificate",
    "replay_resource_lags",
    "resource_lag_bound",
    "run_suite",
    "screen_optional_windows",
    "weighted_resource_work",
]
