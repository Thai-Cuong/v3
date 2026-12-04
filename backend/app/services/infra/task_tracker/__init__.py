"""Unified Redis-backed TaskTracker package (`store` + read-only `aggregator`)."""

from __future__ import annotations

from app.services.infra.task_tracker.aggregator import build_unified_tasks_for_user
from app.services.infra.task_tracker.store import (
    ACTIVE_PUBLISH_SCHEDULED_STATUSES,
    DEFAULT_TASK_TIMEOUT_SEC,
    MAX_FINISHED_TASKS_PER_USER,
    TASK_HASH_TTL_SECONDS,
    VALID_TASK_KINDS,
    VALID_TASK_STATUSES,
    TaskKind,
    TaskStatus,
    TrackedTaskHandle,
    clear_finished_tasks,
    enqueue_task,
    finish_task,
    list_tracked_tasks,
    track_task,
    upsert_task,
)

__all__ = [
    "ACTIVE_PUBLISH_SCHEDULED_STATUSES",
    "DEFAULT_TASK_TIMEOUT_SEC",
    "MAX_FINISHED_TASKS_PER_USER",
    "TASK_HASH_TTL_SECONDS",
    "TaskKind",
    "TaskStatus",
    "TrackedTaskHandle",
    "VALID_TASK_KINDS",
    "VALID_TASK_STATUSES",
    "build_unified_tasks_for_user",
    "clear_finished_tasks",
    "enqueue_task",
    "finish_task",
    "list_tracked_tasks",
    "track_task",
    "upsert_task",
]
