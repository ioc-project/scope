#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Which sessions to remove. Pure: no graph, no clock of its own, so every rule is testable on a list."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass

from scope_retention.policy import RetentionPolicy

AGE = "age"
COUNT = "count"


@dataclass(frozen=True)
class SessionInfo:
    id: str
    timestamp: float | None  # epoch seconds of the session (its end, else its start); None when the graph has none


@dataclass(frozen=True)
class Planned:
    session: SessionInfo
    reasons: tuple[str, ...]  # "age", "count"


def plan(
    sessions: Iterable[SessionInfo],
    policy: RetentionPolicy,
    now: float,
    protected: Collection[str] = (),
) -> list[Planned]:
    """The sessions to remove, oldest first.

    - A session without a time is never removed: the policy cannot tell how old it is. It counts as the newest.
    - ``protected`` sessions (being processed, say) are never removed, but they do take a place in ``max_sessions``.
    - The ``min_sessions`` newest are never removed.
    - ``max_delete_per_run`` keeps the oldest of what is left to remove.
    """
    if not policy.enabled:
        return []
    everything = list(sessions)
    dated = sorted((s for s in everything if s.timestamp is not None), key=lambda s: (s.timestamp, s.id))
    undated = [s for s in everything if s.timestamp is None]

    reasons: dict[str, list[str]] = {}
    if policy.max_age_seconds is not None:
        cutoff = now - policy.max_age_seconds
        for s in dated:
            if s.timestamp < cutoff:  # type: ignore[operator]
                reasons.setdefault(s.id, []).append(AGE)
    if policy.max_sessions is not None:
        excess = len(everything) - policy.max_sessions
        for s in dated[: max(0, excess)]:  # the oldest of the dated ones; undated count as the newest
            reasons.setdefault(s.id, []).append(COUNT)

    # the floor counts the undated sessions among the newest; they are kept anyway
    newest_first = list(reversed(dated))
    kept = {s.id for s in undated}
    kept |= {s.id for s in newest_first[: max(0, policy.min_sessions - len(undated))]}
    kept |= set(protected)

    chosen = [Planned(s, tuple(reasons[s.id])) for s in dated if s.id in reasons and s.id not in kept]
    if policy.max_delete_per_run is not None:
        chosen = chosen[: policy.max_delete_per_run]
    return chosen
