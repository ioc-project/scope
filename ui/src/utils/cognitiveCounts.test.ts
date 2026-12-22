/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { describe, expect, it } from 'vitest';
import { countDetectionsAndRisks } from './cognitiveCounts';

const failure = (name: string, extra: object = {}) => ({
  name,
  confidence: 'high' as const,
  reasoning: '',
  ...extra
});

describe('countDetectionsAndRisks', () => {
  it('has nothing to count without sessions', () => {
    expect(countDetectionsAndRisks(undefined)).toBeNull();
    expect(countDetectionsAndRisks([])).toBeNull();
  });

  it('adds up the findings of every failure of every session', () => {
    expect(
      countDetectionsAndRisks([
        {
          cognitiveFailures: [
            failure('CE-1', { detections: 5, risks: 5 }),
            failure('DC-4', { detections: 1, risks: 2 })
          ]
        },
        { cognitiveFailures: [failure('IE-1', { level: 'risk' })] },
        { cognitiveFailures: [failure('IR-1')] },
        {}
      ])
    ).toEqual({ detections: 7, risks: 8 });
  });

  it('is zero for sessions without failures', () => {
    expect(countDetectionsAndRisks([{ cognitiveFailures: [] }])).toEqual({
      detections: 0,
      risks: 0
    });
  });
});
