"""Structured JSON logging & correlation contextvars across API, Worker, Tunnel, and Signer."""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import Iterator
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

_correlation_id_var: ContextVar[str] = ContextVar("svs_correlation_id", default="")
_job_id_var: ContextVar[str] = ContextVar("svs_job_id", default="")
_user_id_var: ContextVar[str] = ContextVar("svs_user_id", default="")
_machine_id_var: ContextVar[str] = ContextVar("svs_machine_id", default="")


def get_correlation_id() -> str:
    return _correlation_id_var.get()


def get_log_context() -> dict[str, str]:
    ctx: dict[str, str] = {}
    if cid := _correlation_id_var.get():
        ctx["correlation_id"] = cid
    if jid := _job_id_var.get():
        ctx["job_id"] = jid
    if uid := _user_id_var.get():
        ctx["user_id"] = uid
    if mid := _machine_id_var.get():
        ctx["machine_id"] = mid
    return ctx


def set_correlation_id(value: str) -> None:
    _correlation_id_var.set((value or "").strip()[:64])


@contextlib.contextmanager
def bind_log_context(
    *,
    correlation_id: str | None = None,
    job_id: str | None = None,
    user_id: str | None = None,
    machine_id: str | None = None,
) -> Iterator[None]:
    tokens: list[tuple[ContextVar[str], Any]] = []
    if correlation_id is not None:
        tokens.append((_correlation_id_var, _correlation_id_var.set(str(correlation_id)[:64])))
    if job_id is not None:
        tokens.append((_job_id_var, _job_id_var.set(str(job_id)[:64])))
    if user_id is not None:
        tokens.append((_user_id_var, _user_id_var.set(str(user_id)[:64])))
    if machine_id is not None:
        tokens.append((_machine_id_var, _machine_id_var.set(str(machine_id)[:64])))
    try:
        yield
    finally:
        for var, tok in reversed(tokens):
            var.reset(tok)


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON enriched with correlation/job/user/machine IDs."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        payload.update(get_log_context())
        for extra_key in ("correlation_id", "job_id", "user_id", "machine_id"):
            val = getattr(record, extra_key, None)
            if val:
                payload[extra_key] = str(val)
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_structured_logging(level: int = logging.INFO) -> None:
    """Attach StructuredJsonFormatter to the root logger idempotently."""
    root = logging.getLogger()
    if not any(isinstance(getattr(h, "formatter", None), StructuredJsonFormatter) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(StructuredJsonFormatter())
        root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
