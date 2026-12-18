#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""OTLP/HTTP endpoint that normalizes every span and log it receives."""

from .engine import RowEngine
from .otlp import decode_logs, decode_traces
from .pipeline import Pipeline
from .server import make_server
from .store import MemoryFacts

__all__ = [
    "MemoryFacts",
    "Pipeline",
    "RowEngine",
    "decode_logs",
    "decode_traces",
    "make_server",
]
