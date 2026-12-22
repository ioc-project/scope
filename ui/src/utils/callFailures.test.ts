/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { describe, expect, it } from 'vitest';
import { CallCognitiveFailure } from '@/api/kgInspectorApi';
import { groupCallFailures } from './callFailures';

const finding = (
  id: string,
  name: string,
  level?: 'detection' | 'risk'
): CallCognitiveFailure => ({ id, name, level, reasoning: `why ${id}` });

describe('groupCallFailures', () => {
  it('is empty without failures', () => {
    expect(groupCallFailures([])).toEqual([]);
  });

  it('groups the findings of a failure, apart for detections and risks', () => {
    const groups = groupCallFailures([
      ...[1, 2, 3, 4, 5].map((i) => finding(`d${i}`, 'CE-1', 'detection')),
      ...[1, 2, 3, 4].map((i) => finding(`r${i}`, 'CE-1', 'risk'))
    ]);
    expect(groups.map((g) => [g.name, g.level, g.failures.length])).toEqual([
      ['CE-1', 'detection', 5],
      ['CE-1', 'risk', 4]
    ]);
  });

  it('puts the detections first, then the risks, the most numerous first', () => {
    const groups = groupCallFailures([
      finding('1', 'AA-1', 'risk'),
      finding('2', 'AA-1', 'risk'),
      finding('3', 'ZZ-1', 'risk'),
      finding('4', 'ZZ-1', 'risk'),
      finding('5', 'ZZ-1', 'risk'),
      finding('6', 'ZZ-1', 'detection'),
      finding('7', 'BB-1', 'detection'),
      finding('8', 'BB-1', 'detection'),
      finding('9', 'CC-1', 'detection'),
      finding('10', 'CC-1', 'detection')
    ]);
    // 2 BB-1 and 2 CC-1 tie: by code
    expect(groups.map((g) => [g.key, g.failures.length])).toEqual([
      ['BB-1:detection', 2],
      ['CC-1:detection', 2],
      ['ZZ-1:detection', 1],
      ['ZZ-1:risk', 3],
      ['AA-1:risk', 2]
    ]);
  });

  it('counts a finding without a level as a detection', () => {
    const [group] = groupCallFailures([
      finding('1', 'CE-1'),
      finding('2', 'CE-1', 'detection')
    ]);
    expect(group).toMatchObject({ level: 'detection' });
    expect(group.failures.map((f) => f.id)).toEqual(['1', '2']);
  });
});
