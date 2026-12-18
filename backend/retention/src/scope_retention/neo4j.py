#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""The knowledge graph in Neo4j: list its sessions and remove one with everything that belongs to it.

What belongs to a session:

- the nodes that carry its ``sessionId`` (the session itself, its calls, states and transitions);
- the results that hang off those nodes by a relationship and carry no ``sessionId`` of their own: metric results
  (``MetricResult -[:measures]-> node``) and cognitive failure reports (``CognitiveFailureReport -[:reportsOn]-> node``).

What is shared by sessions stays: the definitions of the MAS, its agents, tools, models and processing steps, and the
metric definitions have no ``sessionId`` and are used by every session.

The session node is removed last, so a run that stops half way leaves a session that is still listed and is
finished at the next run.

``connector`` is anything with ``execute(query, params) -> list[dict]`` (the SCOPE connector is one).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any, Protocol

from scope_retention.planner import SessionInfo

logger = logging.getLogger(__name__)

SESSION_LABELS = ("MASCall", "AgentCall", "LLMCall", "ToolCall", "ProcessingCall", "State", "Transition")
ROOT_LABEL = "Session"
# (label, relationship): a node of that label with that relationship to a node of the session
DEPENDENTS = (("MetricResult", "measures"), ("CognitiveFailureReport", "reportsOn"))
TIME_PROPERTIES = ("endTime", "startTime")

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class Connector(Protocol):
    def execute(self, query: str, params: dict[str, Any] | None = None) -> Any: ...


def _safe(name: str) -> str:
    """Labels, relationship types and properties are written into the query: only plain identifiers."""
    if not _IDENTIFIER.match(name):
        raise ValueError(f"not a plain identifier: {name!r}")
    return name


class Neo4jSessionGraph:
    def __init__(
        self,
        connector: Connector,
        root_label: str = ROOT_LABEL,
        session_labels: Sequence[str] = SESSION_LABELS,
        dependents: Sequence[tuple[str, str]] = DEPENDENTS,
        time_properties: Sequence[str] = TIME_PROPERTIES,
        batch_size: int = 5000,
    ):
        self.db = connector
        self.root = _safe(root_label)
        self.labels = [_safe(label) for label in session_labels if label != root_label]
        self.dependents = [(_safe(label), _safe(rel)) for label, rel in dependents]
        self.time_properties = [_safe(p) for p in time_properties]
        self.batch_size = max(1, int(batch_size))

    def ensure_indexes(self) -> list[str]:
        """An index on ``sessionId`` per label, so that removing a session does not scan the whole label.

        Only the missing ones are created (and returned): ``IF NOT EXISTS`` alone makes the server send a notice each time.
        """
        existing = {
            (label, tuple(r.get("properties") or ()))
            for r in self.db.execute("SHOW INDEXES YIELD labelsOrTypes, properties")
            for label in (r.get("labelsOrTypes") or ())
        }
        created = []
        for label in [self.root, *self.labels]:
            if (label, ("sessionId",)) not in existing:
                self.db.execute(
                    f"CREATE INDEX {label.lower()}_session_id IF NOT EXISTS FOR (n:{label}) ON (n.sessionId)"
                )
                created.append(label)
        return created

    def list_sessions(self) -> list[SessionInfo]:
        # the times are stored as strings of epoch seconds: toFloat is null for anything else
        time = ", ".join(f"toFloat(s.{p})" for p in self.time_properties)
        rows = self.db.execute(
            f"MATCH (s:{self.root}) RETURN coalesce(s.sessionId, s.id) AS id, coalesce({time}) AS ts"
        )
        return [SessionInfo(str(r["id"]), None if r["ts"] is None else float(r["ts"])) for r in rows if r.get("id")]

    def _drain(self, query: str, session_id: str) -> int:
        """Run a ``... RETURN count(*) AS removed`` delete in batches until a batch is not full."""
        total = 0
        while True:
            rows = self.db.execute(query, {"sid": session_id, "batch": self.batch_size})
            removed = int(rows[0]["removed"]) if rows else 0
            total += removed
            if removed < self.batch_size:
                return total

    def delete_session(self, session_id: str) -> int:
        """Remove the session and what belongs to it. Returns the number of nodes removed."""
        removed = 0
        for dependent, rel in self.dependents:  # first: they are found through the nodes they point at
            for label in [self.root, *self.labels]:
                removed += self._drain(
                    f"MATCH (n:{label} {{sessionId: $sid}})<-[:{rel}]-(r:{dependent}) "
                    "WITH DISTINCT r LIMIT $batch DETACH DELETE r RETURN count(*) AS removed",
                    session_id,
                )
        for label in [*self.labels, self.root]:  # the root last
            removed += self._drain(
                f"MATCH (n:{label} {{sessionId: $sid}}) WITH n LIMIT $batch DETACH DELETE n RETURN count(*) AS removed",
                session_id,
            )
        return removed
