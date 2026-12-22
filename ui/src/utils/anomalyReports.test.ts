/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { describe, expect, it } from 'vitest';
import { parseAnomalyReports } from './anomalyReports';

const report = (metadata: object | string, outliers: string[]) => ({
  metadata: typeof metadata === 'string' ? metadata : JSON.stringify(metadata),
  outliers_values: outliers
});

describe('parseAnomalyReports', () => {
  it('lists the metrics on which each session is an outlier', () => {
    const { metricsBySession } = parseAnomalyReports([
      report({ metric: 'accuracy' }, ['s0']),
      report({ metric: 'completeness' }, ['s0', 's1'])
    ]);
    expect([...(metricsBySession.get('s0') ?? [])]).toEqual([
      'accuracy',
      'completeness'
    ]);
    expect([...(metricsBySession.get('s1') ?? [])]).toEqual(['completeness']);
  });

  it('lists the layers apart from the metrics', () => {
    const { metricsBySession, layersBySession } = parseAnomalyReports([
      report({ layer: 'text' }, ['s0']),
      report({ layer: 'graph' }, ['s0', 's2'])
    ]);
    expect([...(layersBySession.get('s0') ?? [])]).toEqual(['text', 'graph']);
    expect([...(layersBySession.get('s2') ?? [])]).toEqual(['graph']);
    expect(metricsBySession.size).toBe(0);
  });

  it('reads how anomalous the sessions are', () => {
    const { fusedScores } = parseAnomalyReports([
      report({ metric: 'accuracy', fused_scores: { s0: 4.01 } }, ['s0']),
      report({ layer: 'text', fused_scores: { s0: 4.01 } }, ['s0'])
    ]);
    expect(fusedScores.get('s0')).toBe(4.01);
  });

  it('leaves out what has no metric and no layer, or cannot be read', () => {
    const parsed = parseAnomalyReports([
      // a report of the text layer from before the layers were told apart
      report({ model_name: 'isolation_forest' }, ['s9']),
      report('not json', ['s8']),
      report({ layer: 'other' }, ['s7'])
    ]);
    expect(parsed.metricsBySession.size).toBe(0);
    expect(parsed.layersBySession.size).toBe(0);
    expect(parsed.fusedScores.size).toBe(0);
  });
});
