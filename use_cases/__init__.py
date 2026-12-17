"""Practical operational use cases exercising branchlab checkpoint time travel."""
from __future__ import annotations

from typing import Any

from . import (
    dual_reviewer_approval_replay,
    postmortem_counterfactual_audit,
    release_advisory_localization,
)
from ._validation import fresh_copy, require_strict_int

USE_CASE_MODULES = (
    release_advisory_localization,
    dual_reviewer_approval_replay,
    postmortem_counterfactual_audit,
)

USE_CASE_REGISTRY: dict[str, Any] = {
    mod.USE_CASE_META["slug"]: mod for mod in USE_CASE_MODULES
}


def list_use_cases() -> list[dict[str, str]]:
    """Return defensive copies of metadata for all registered use cases."""
    return [fresh_copy(mod.USE_CASE_META) for mod in USE_CASE_MODULES]


def run_all_use_cases(seed: int = 42, *, slug: str | None = None) -> dict[str, Any]:
    """Execute all (or one selected) practical use cases and return structured results."""
    require_strict_int(seed, "seed")
    if slug is not None:
        if not isinstance(slug, str) or slug not in USE_CASE_REGISTRY:
            valid = ", ".join(sorted(USE_CASE_REGISTRY))
            raise ValueError(f"Unknown use case {slug!r}; expected one of: {valid}")
        modules = (USE_CASE_REGISTRY[slug],)
    else:
        modules = USE_CASE_MODULES

    entries = [mod.run_default(seed=seed) for mod in modules]
    return fresh_copy({"use_cases": entries})


__all__ = [
    "USE_CASE_MODULES",
    "USE_CASE_REGISTRY",
    "dual_reviewer_approval_replay",
    "list_use_cases",
    "postmortem_counterfactual_audit",
    "release_advisory_localization",
    "run_all_use_cases",
]
