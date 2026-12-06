"""Choose between ordinary and verified-origin native schedules.

This is an outer scheduling comparison: both programs are independently built,
scheduled and allocated. It does not represent one combined CP-SAT model.
"""


def _score(stats):
    try:
        cycles, peak = stats["cycles"], stats["peak_live"]
    except (KeyError, TypeError) as error:
        raise ValueError("native scheduler must report cycles and peak_live") from error
    if type(cycles) is not int or type(peak) is not int or cycles < 0 or peak < 0:
        raise ValueError("invalid native scheduling metrics")
    return cycles, peak


def choose(builder, kwargs, certificate):
    """Return the lower (cycles, peak) schedule; ties retain the original.

    The caller owns any deterministic CP-SAT budgets and solver lease. External
    output paths are refused so two builds cannot overwrite each other's files.
    A refused candidate returns the original and records the exception.
    """
    if (
        kwargs.get("output_json") is not None
        or "origin_certificate_json" in kwargs
        or "origin_speculative" in kwargs
    ):
        raise ValueError(
            "choice comparison requires no output path or origin build flags"
        )
    if not isinstance(certificate, str) or not certificate:
        raise ValueError("expected a nonempty certificate")
    original, original_stats = builder(**kwargs)
    original_score = _score(original_stats)
    try:
        candidate, candidate_stats = builder(
            **{**kwargs, "origin_certificate_json": certificate, "origin_speculative": True}
        )
        candidate_score = _score(candidate_stats)
    except (ValueError, RuntimeError) as error:
        return (
            original,
            original_stats,
            {
                "selected": "original",
                "original": original_score,
                "candidate_error": f"{type(error).__name__}: {error}",
            },
        )
    if candidate_score < original_score:
        return (
            candidate,
            candidate_stats,
            {
                "selected": "narrowed",
                "original": original_score,
                "candidate": candidate_score,
            },
        )
    return (
        original,
        original_stats,
        {
            "selected": "original",
            "original": original_score,
            "candidate": candidate_score,
        },
    )
