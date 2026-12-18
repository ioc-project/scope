/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { COGNITIVE_FAILURE_TAXONOMY } from '@/common/cognitiveFailureTaxonomy';
import { CognitiveFailure } from '@/types/scope.type';

// What a row needs of a failure: the session ones and the ones found at a call fit.
export type FailureLike = Pick<
  CognitiveFailure,
  'name' | 'reasoning' | 'level'
>;

export interface SessionFailureRow {
  code: string;
  title: string;
  level: 'detection' | 'risk';
  reasoning: string;
}

// The failures of a session as rows to show: what happened before what could
// happen, then by code. Without a level, a failure is a detection.
export const sessionFailureRows = (
  failures: FailureLike[] | null | undefined
): SessionFailureRow[] =>
  (failures ?? [])
    .map((failure) => ({
      code: failure.name,
      title: COGNITIVE_FAILURE_TAXONOMY[failure.name]?.title ?? failure.name,
      level:
        failure.level === 'risk' ? ('risk' as const) : ('detection' as const),
      reasoning: failure.reasoning
    }))
    .sort(
      (a, b) =>
        Number(a.level === 'risk') - Number(b.level === 'risk') ||
        a.code.localeCompare(b.code)
    );
