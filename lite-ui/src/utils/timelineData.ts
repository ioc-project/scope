/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import {
  ApplicationSummaryMetricsValue,
  TimelineData,
  Unit
} from '@/types/scope.type';

/**
 * The points of an application metric as the charts take them.
 *
 * The API gives a score as a fraction (0.24 for 24%) and the chart multiplies a percentage by 100, so the fraction
 * is kept as it is: rounding it here would turn 0.24 into 0 (and 0.6 into 1), a score under 50% into "0%".
 * A scalar (a count) goes through unchanged.
 */
export const toTimelineData = (
  values: ApplicationSummaryMetricsValue[],
  scalar = false
): TimelineData[] =>
  values.map(([timestamp, pointValue]) => ({
    timestamp: new Date(timestamp * 1000).toISOString(),
    sessionIDs: ['_'],
    value: { unit: scalar ? Unit.Scalar : Unit.Percentage, value: pointValue }
  }));
