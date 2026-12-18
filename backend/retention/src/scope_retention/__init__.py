#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Retention for the SCOPE knowledge graph: remove the sessions that are too old or too many, by a policy."""

from scope_retention.neo4j import Neo4jSessionGraph
from scope_retention.planner import Planned, SessionInfo, plan
from scope_retention.policy import RetentionPolicy
from scope_retention.pruner import PeriodicPruner, PruneReport, SessionGraph, prune

__all__ = [
    "Neo4jSessionGraph",
    "PeriodicPruner",
    "Planned",
    "PruneReport",
    "RetentionPolicy",
    "SessionGraph",
    "SessionInfo",
    "plan",
    "prune",
]
