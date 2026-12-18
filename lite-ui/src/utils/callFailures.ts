/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { CallCognitiveFailure } from '@/api/kgInspectorApi';

export interface CallFailureGroup {
  key: string;
  // Taxonomy code of the failure, e.g. 'CE-1'
  name: string;
  level: 'detection' | 'risk';
  failures: CallCognitiveFailure[];
}

/**
 * The findings grouped by failure and level: five detections and four risks of
 * CE-1 are two groups. The detections come first, then the risks, the most
 * numerous first in each (then by code). A finding without a level is a
 * detection.
 */
export const groupCallFailures = (
  failures: CallCognitiveFailure[]
): CallFailureGroup[] => {
  const groups = new Map<string, CallFailureGroup>();
  for (const failure of failures) {
    const level = failure.level === 'risk' ? 'risk' : 'detection';
    const key = `${failure.name}:${level}`;
    const group = groups.get(key);
    if (group) {
      group.failures.push(failure);
    } else {
      groups.set(key, { key, name: failure.name, level, failures: [failure] });
    }
  }
  return [...groups.values()].sort(
    (a, b) =>
      Number(a.level === 'risk') - Number(b.level === 'risk') ||
      b.failures.length - a.failures.length ||
      a.name.localeCompare(b.name)
  );
};
