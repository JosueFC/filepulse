"""Shared base exception for app.core.

Every core module raises its own specific error (IngestionError,
ConfigError, ...) so callers can catch precisely what they expect. They
all share this common ancestor so code that just wants to catch "any
FilePulse core error" — a top-level UI handler, for instance — has a
single type to catch instead of an ever-growing tuple.
"""

from __future__ import annotations


class FilePulseError(ValueError):
    """Base class for all errors raised by app.core modules."""
