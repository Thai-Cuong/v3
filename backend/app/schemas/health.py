"""Pydantic schemas for health and liveness endpoints."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class LivenessResponse(BaseModel):
    ok: bool


class HealthCheckResponse(BaseModel):
    ok: bool
    version: str
    postgres_ok: bool
    redis_queue_ok: bool
    redis_cache_ok: bool
    signer_ok: bool
    cached_at: datetime
