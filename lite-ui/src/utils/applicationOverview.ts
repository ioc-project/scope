/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

// What the applications page shows of each application: its cognitive detections
// and risks, and its health score. A figure that cannot be computed (the metrics or
// the failure detection did not run) is `null`, never a default value.

import {
  ApplicationSummaryMetrics,
  ApplicationSummaryQualityMetric,
  SessionWithCognitionProtocols
} from '@/types/scope.type';
import { computeHealthScore, countLevels } from './cognitiveHealth';
import { computeOverallPerformance, computeOverallQuality } from './metrics';

export interface ApplicationOverview {
  detections: number | null;
  risks: number | null;
  healthScore: number | null;
}

export const NO_OVERVIEW: ApplicationOverview = {
  detections: null,
  risks: null,
  healthScore: null
};

const hasValues = (metrics: ApplicationSummaryQualityMetric[] | undefined) =>
  (metrics ?? []).some((metric) => (metric.values ?? []).length > 0);

/** The score (0-100) of the quality metrics, `null` without any value. */
export const qualityScore = (
  summary: ApplicationSummaryMetrics | null | undefined
): number | null =>
  hasValues(summary?.quality) ? computeOverallQuality(summary!.quality) : null;

/** The score (0-100) of the performance metrics, `null` without any value. */
export const performanceScore = (
  summary: ApplicationSummaryMetrics | null | undefined
): number | null =>
  hasValues(summary?.performance)
    ? computeOverallPerformance(summary!.performance)
    : null;

/** The cognitive health score (0-100), `null` without sessions. No failure found is a score of 100. */
export const cognitiveScore = (
  sessions: SessionWithCognitionProtocols[] | null | undefined
): number | null => (sessions ? computeHealthScore(sessions) : null);

/** Detections and risks of the sessions, added up (none found is zero); `null` without sessions. */
export const countDetectionsAndRisks = (
  sessions: SessionWithCognitionProtocols[] | null | undefined
): { detections: number; risks: number } | null => {
  if (!sessions || sessions.length === 0) {
    return null;
  }
  return sessions.reduce(
    (total, session) => {
      const { detections, risks } = countLevels(
        session.cognitiveFailures ?? []
      );
      return {
        detections: total.detections + detections,
        risks: total.risks + risks
      };
    },
    { detections: 0, risks: 0 }
  );
};

/** The average of the quality, performance and cognitive health scores; `null` unless all three are known. */
export const healthScoreOf = (
  quality: number | null,
  performance: number | null,
  cognitive: number | null
): number | null =>
  quality === null || performance === null || cognitive === null
    ? null
    : Math.round((quality + performance + cognitive) / 3);

export const buildApplicationOverview = (
  summary: ApplicationSummaryMetrics | null | undefined,
  sessions: SessionWithCognitionProtocols[] | null | undefined
): ApplicationOverview => {
  const counts = countDetectionsAndRisks(sessions);
  return {
    detections: counts?.detections ?? null,
    risks: counts?.risks ?? null,
    healthScore: healthScoreOf(
      qualityScore(summary),
      performanceScore(summary),
      cognitiveScore(sessions)
    )
  };
};
