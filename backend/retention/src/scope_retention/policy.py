#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""What to keep: the limits a user sets, validated once."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RetentionPolicy:
    """Which sessions are too old or too many. With no limit set the policy is disabled and removes nothing.

    max_age_seconds:
        Sessions older than this are removed. The age is that of the session's own time (its end, else its start).
    max_sessions:
        At most this many sessions are kept: the oldest ones beyond it are removed.
    min_sessions:
        The newest sessions that are never removed, whatever the other limits say (a floor, against a wrong
        clock or an aggressive age).
    max_delete_per_run:
        Remove at most this many sessions in one run, oldest first (the rest goes at the next run). ``None`` is no cap.
    dry_run:
        Plan and report, delete nothing.
    """

    max_age_seconds: float | None = None
    max_sessions: int | None = None
    min_sessions: int = 0
    max_delete_per_run: int | None = None
    dry_run: bool = False

    def __post_init__(self) -> None:
        if self.max_age_seconds is not None and self.max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be positive")
        if self.max_sessions is not None and self.max_sessions < 1:
            raise ValueError("max_sessions must be at least 1")
        if self.min_sessions < 0:
            raise ValueError("min_sessions must not be negative")
        if self.max_delete_per_run is not None and self.max_delete_per_run < 1:
            raise ValueError("max_delete_per_run must be at least 1")

    @property
    def enabled(self) -> bool:
        return self.max_age_seconds is not None or self.max_sessions is not None

    @classmethod
    def from_days(cls, max_age_days: float | None = None, **kwargs) -> "RetentionPolicy":
        return cls(max_age_seconds=None if max_age_days is None else max_age_days * 86400.0, **kwargs)
