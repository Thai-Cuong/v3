"""Shared safe parsing utilities for UUIDs, numbers, booleans, and JSON dicts."""

from __future__ import annotations

import uuid
from typing import Any

from app.core.errors import AppError, ErrorCode


def parse_uuid(value: str | uuid.UUID, *, field_name: str = "id") -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise AppError(
            status_code=400,
            code=ErrorCode.BAD_REQUEST,
            message=f"Giá trị {field_name} không đúng định dạng UUID.",
        ) from exc


def safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "" or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        try:
            return int(float(str(val).strip()))
        except (TypeError, ValueError):
            return default


def safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or isinstance(val, bool):
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def opt_bool(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    return None


def as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}
