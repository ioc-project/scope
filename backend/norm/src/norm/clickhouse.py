#  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
#  SPDX-License-Identifier: Apache-2.0
"""Shared helpers for raw ClickHouse telemetry exports."""

from datetime import datetime, timezone


def parse_timestamp(value: str) -> float:
    """Parse a ClickHouse timestamp as Unix seconds."""
    date_part, _, fractional = value.partition(".")
    dt = datetime.strptime(date_part, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    fractional = (fractional + "000000000")[:9]
    return (int(dt.timestamp()) * 1_000_000_000 + int(fractional)) / 1e9
