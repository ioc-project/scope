/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { CognitiveFailure } from '@/types/scope.type';

/** Detections and risks of a failure of a session: all its findings, or one by its level when it does not count them. */
export const findingCounts = (
  failure: Pick<CognitiveFailure, 'level' | 'detections' | 'risks'>
): { detections: number; risks: number } =>
  failure.detections === undefined && failure.risks === undefined
    ? failure.level === 'risk'
      ? { detections: 0, risks: 1 }
      : { detections: 1, risks: 0 }
    : { detections: failure.detections ?? 0, risks: failure.risks ?? 0 };

/**
 * Detections and risks of the sessions, added up (none found is zero). `null`
 * without sessions: there is nothing to count.
 */
export const countDetectionsAndRisks = (
  sessions: { cognitiveFailures?: CognitiveFailure[] }[] | null | undefined
): { detections: number; risks: number } | null => {
  if (!sessions || sessions.length === 0) return null;
  const total = { detections: 0, risks: 0 };
  for (const session of sessions) {
    for (const failure of session.cognitiveFailures ?? []) {
      const counts = findingCounts(failure);
      total.detections += counts.detections;
      total.risks += counts.risks;
    }
  }
  return total;
};
