/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

export interface OutlierDelta {
  /** "+34%", "-12.5 pts", "+0.12 $"... */
  text: string;
  direction: 'up' | 'down' | 'flat';
  /** Green when the move is an improvement, red when it is a regression. */
  tone: 'good' | 'bad' | 'neutral';
}

export interface OutlierMetricWithRootContributorAgent {
  metricKey: string;
  metricValue: string;
  delta?: OutlierDelta;
  expectedValue: string;
  rootContributorAgent: string;
}
