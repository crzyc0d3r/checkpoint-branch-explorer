"""Shared strict input validation and defensive-copy utilities for use cases."""
from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any


def require_strict_int(value: Any, name: str, *, min_value: int | None = None,
                       max_value: int | None = None) -> int:
    """Require an exact int (rejecting bool, float, and non-int values)."""
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer, got {type(value).__name__}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {value}")
    return value


def require_finite_float(value: Any, name: str, *, min_value: float | None = None,
                         max_value: float | None = None) -> float:
    """Require a finite numeric value (rejecting bool, NaN, and Inf)."""
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number, got {type(value).__name__}")
    fval = float(value)
    if not math.isfinite(fval):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if min_value is not None and fval < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {fval}")
    if max_value is not None and fval > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {fval}")
    return fval


def require_nonempty_str(value: Any, name: str) -> str:
    """Require a non-empty, non-whitespace string."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def require_decision(value: Any, name: str = "approval") -> str:
    """Require a strict 'yes' or 'no' decision string."""
    if not isinstance(value, str) or value not in ("yes", "no"):
        raise ValueError(f"{name} must be 'yes' or 'no'")
    return value


def require_concrete_sequence(value: Any, name: str, *, min_len: int = 1) -> list[Any]:
    """Require a concrete list or tuple (rejecting generators, sets, dicts, str, bytes)."""
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{name} must be a list or tuple, got {type(value).__name__}")
    if len(value) < min_len:
        raise ValueError(f"{name} must contain at least {min_len} item(s)")
    return list(value)


def require_notes(value: Any, name: str = "notes", *, allow_empty: bool = True) -> list[str]:
    """Validate and copy a list/tuple of non-empty note strings."""
    raw = require_concrete_sequence(value, name, min_len=0 if allow_empty else 1)
    cleaned: list[str] = []
    for idx, item in enumerate(raw):
        cleaned.append(require_nonempty_str(item, f"{name}[{idx}]"))
    return cleaned


def require_mapping(value: Any, name: str, *, required_keys: set[str],
                    allowed_keys: set[str]) -> dict[str, Any]:
    """Validate a dict record with required and allowed keys, returning a shallow copy."""
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a dict, got {type(value).__name__}")
    for key in value:
        if not isinstance(key, str):
            raise ValueError(f"{name} keys must be strings, got {type(key).__name__}")
    keys = set(value.keys())
    missing = sorted(required_keys - keys)
    if missing:
        raise ValueError(f"{name} missing required key(s): {', '.join(missing)}")
    extra = sorted(keys - allowed_keys)
    if extra:
        raise ValueError(f"{name} has unsupported key(s): {', '.join(extra)}")
    return dict(value)


def require_optional_path(value: Any, name: str = "store_path") -> Path | None:
    """Validate an optional filesystem path."""
    if value is None:
        return None
    if isinstance(value, Path):
        if not str(value).strip():
            raise ValueError(f"{name} must not be empty")
        return value
    if isinstance(value, str):
        if not value.strip():
            raise ValueError(f"{name} must not be empty")
        return Path(value)
    raise ValueError(f"{name} must be a Path, str, or None, got {type(value).__name__}")


def fresh_copy(obj: Any) -> Any:
    """Return an independent deep copy of a nested JSON-compatible structure."""
    return copy.deepcopy(obj)
