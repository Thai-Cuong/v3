"""Shared SQLAlchemy 2.0 DeclarativeBase for all 30 V3 tables."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base ORM declarative model."""
