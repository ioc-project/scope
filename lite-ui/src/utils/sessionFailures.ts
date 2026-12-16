/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { COGNITIVE_FAILURE_TAXONOMY } from '@/common/cognitiveFailureTaxonomy';
import { CognitiveFailure } from '@/types/scope.type';

export interface SessionFailureRow {
  code: string;
  title: string;
  level: 'detection' | 'risk';
  confidence: CognitiveFailure['confidence'];
  reasoning: string;
}

const CONFIDENCE_ORDER = { high: 0, medium: 1, low: 2 };

// The failures of a session as rows to show: what happened before what could
// happen, then the most confident first, then by code. Without a level, a
// failure is a detection.
export const sessionFailureRows = (
  failures: CognitiveFailure[] | null | undefined
): SessionFailureRow[] =>
  (failures ?? [])
    .map((failure) => ({
      code: failure.name,
      title: COGNITIVE_FAILURE_TAXONOMY[failure.name]?.title ?? failure.name,
      level:
        failure.level === 'risk' ? ('risk' as const) : ('detection' as const),
      confidence: failure.confidence,
      reasoning: failure.reasoning
    }))
    .sort(
      (a, b) =>
        Number(a.level === 'risk') - Number(b.level === 'risk') ||
        CONFIDENCE_ORDER[a.confidence] - CONFIDENCE_ORDER[b.confidence] ||
        a.code.localeCompare(b.code)
    );
