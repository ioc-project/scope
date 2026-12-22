/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { COGNITIVE_FAILURE_TAXONOMY } from '@/common/cognitiveFailureTaxonomy';
import {
  CognitiveFailure,
  CognitiveFailureConfidence
} from '@/types/scope.type';

// What a row needs of a failure: the session ones and the ones found at a call fit.
export type FailureLike = Pick<
  CognitiveFailure,
  'name' | 'reasoning' | 'level'
> &
  Partial<Pick<CognitiveFailure, 'confidence'>>;

export interface SessionFailureRow {
  code: string;
  title: string;
  level: 'detection' | 'risk';
  reasoning: string;
  confidence?: CognitiveFailureConfidence;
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
      reasoning: failure.reasoning,
      confidence: failure.confidence
    }))
    .sort(
      (a, b) =>
        Number(a.level === 'risk') - Number(b.level === 'risk') ||
        a.code.localeCompare(b.code)
    );

export interface FailureGroup {
  code: string;
  title: string;
  detections: number;
  risks: number;
  // Each detection and risk, the detections first.
  findings: SessionFailureRow[];
}

// What a group needs of a failure: the findings it reports, when it lists them.
export type GroupableFailure = FailureLike &
  Partial<Pick<CognitiveFailure, 'findings'>>;

/**
 * The failures of a session grouped by code: how many detections and risks each
 * has, and each of them with its own explanation. A failure that does not list
 * its findings counts as one. The codes with the most detections come first.
 */
export const failureGroups = (
  failures: GroupableFailure[] | null | undefined
): FailureGroup[] => {
  const groups = new Map<string, FailureGroup>();
  for (const failure of failures ?? []) {
    const rows = sessionFailureRows(
      failure.findings?.length
        ? failure.findings.map((finding) => ({
            name: failure.name,
            ...finding
          }))
        : [failure]
    );
    const group = groups.get(failure.name) ?? {
      code: failure.name,
      title: COGNITIVE_FAILURE_TAXONOMY[failure.name]?.title ?? failure.name,
      detections: 0,
      risks: 0,
      findings: []
    };
    for (const row of rows) {
      group.findings.push(row);
      if (row.level === 'risk') group.risks += 1;
      else group.detections += 1;
    }
    groups.set(failure.name, group);
  }
  return [...groups.values()].sort(
    (a, b) =>
      b.detections - a.detections ||
      b.risks - a.risks ||
      a.code.localeCompare(b.code)
  );
};
