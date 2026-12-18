/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { describe, expect, it } from 'vitest';
import {
  ApplicationSummaryMetrics,
  CognitiveFailure,
  SessionWithCognitionProtocols
} from '@/types/scope.type';
import {
  buildApplicationOverview,
  cognitiveScore,
  countDetectionsAndRisks,
  healthScoreOf,
  performanceScore,
  qualityScore
} from './applicationOverview';

const session = (
  cognitiveFailures: Partial<CognitiveFailure>[] | null,
  extra: Partial<SessionWithCognitionProtocols> = {}
) =>
  ({
    sessionId: 's',
    cognitiveFailures,
    ...extra
  }) as SessionWithCognitionProtocols;

const failure = (level?: 'detection' | 'risk') => ({
  name: 'F1',
  confidence: 'high' as const,
  reasoning: '',
  level
});

const point = (v: number): [string, number] => ['2026-01-01', v];

const summary = (
  quality: number[] | null,
  performance: boolean
): ApplicationSummaryMetrics =>
  ({
    applicationName: 'app',
    reliability: [],
    quality: quality ? [{ metric_name: 'Q', values: quality.map(point) }] : [],
    performance: performance
      ? [
          { metric_name: 'LLMErrorRate', values: [point(0)] },
          { metric_name: 'ToolErrorRate', values: [point(0)] },
          { metric_name: 'WorkflowEfficiency', values: [point(1)] },
          { metric_name: 'CyclesCount', values: [point(0)] }
        ]
      : []
  }) as unknown as ApplicationSummaryMetrics;

describe('countDetectionsAndRisks', () => {
  it('adds up the detections and risks of the sessions', () => {
    expect(
      countDetectionsAndRisks([
        session([failure('detection'), failure('risk')]),
        session([failure('risk')]),
        session([failure()]) // no level: a detection
      ])
    ).toEqual({ detections: 2, risks: 2 });
  });

  it('is zero when the sessions have no failure, null without sessions', () => {
    expect(countDetectionsAndRisks(undefined)).toBeNull();
    expect(countDetectionsAndRisks([])).toBeNull();
    expect(countDetectionsAndRisks([session([]), session(null)])).toEqual({
      detections: 0,
      risks: 0
    });
  });
});

describe('scores', () => {
  it('are null without values', () => {
    expect(qualityScore(undefined)).toBeNull();
    expect(qualityScore(summary(null, false))).toBeNull();
    expect(performanceScore(summary(null, false))).toBeNull();
    expect(cognitiveScore(null)).toBeNull();
    expect(cognitiveScore([])).toBeNull();
  });

  it('are computed from the metrics and the failures', () => {
    expect(qualityScore(summary([0.8], false))).toBe(80);
    expect(performanceScore(summary(null, true))).toBe(100);
    expect(cognitiveScore([session([failure('detection')])])).toBe(65);
    expect(cognitiveScore([session([])])).toBe(100); // none found
  });
});

describe('health score', () => {
  it('averages the three scores, and is null unless all are known', () => {
    expect(healthScoreOf(80, 60, 70)).toBe(70);
    expect(healthScoreOf(null, 60, 70)).toBeNull();
    expect(healthScoreOf(80, null, 70)).toBeNull();
    expect(healthScoreOf(80, 60, null)).toBeNull();
  });

  it('builds the overview of an application', () => {
    expect(
      buildApplicationOverview(summary([1], true), [session([failure('risk')])])
    ).toEqual({ detections: 0, risks: 1, healthScore: 99 });
    // A cognitive health of 100 means no detection and no risk.
    expect(buildApplicationOverview(summary([1], true), [session([])])).toEqual(
      {
        detections: 0,
        risks: 0,
        healthScore: 100
      }
    );
    expect(buildApplicationOverview(null, null)).toEqual({
      detections: null,
      risks: null,
      healthScore: null
    });
  });
});
