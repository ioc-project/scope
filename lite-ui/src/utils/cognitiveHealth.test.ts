/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { describe, expect, it } from 'vitest';
import {
  CognitiveFailure,
  SessionWithCognitionProtocols
} from '@/types/scope.type';
import {
  buildCognitiveHealth,
  buildCognitiveHealthDetails,
  buildFailurePatterns,
  computeHealthScore,
  healthStatus,
  sessionsWithFailure,
  toImpactedSession,
  withSessionTotals
} from './cognitiveHealth';

const failure = (
  name: string,
  confidence: CognitiveFailure['confidence'] = 'high',
  extra: Partial<CognitiveFailure> = {}
): CognitiveFailure => ({
  name,
  confidence,
  reasoning: `${name} ${confidence}`,
  ...extra
});

const session = (
  sessionId: string,
  failures: CognitiveFailure[],
  extra: Partial<SessionWithCognitionProtocols> = {}
): SessionWithCognitionProtocols => ({
  sessionId,
  timestamp: '1000',
  agents: ['planner'],
  llms: [],
  tokens: 10,
  status: 'done',
  cost: 0.5,
  duration: 100,
  cognitiveFailures: failures,
  ...extra
});

describe('computeHealthScore', () => {
  it('is null without sessions', () => {
    expect(computeHealthScore([])).toBeNull();
  });

  it('is 100 when no session has a failure', () => {
    expect(computeHealthScore([session('a', []), session('b', [])])).toBe(100);
  });

  it('is 30 when every session has a high confidence detection', () => {
    expect(
      computeHealthScore([
        session('a', [failure('IR-1')]),
        session('b', [failure('CC-3')])
      ])
    ).toBe(30);
  });

  it('weighs a risk half as much as a detection of the same confidence', () => {
    const detection = failure('IR-1', 'high', { level: 'detection' });
    const risk = failure('IR-1', 'high', { level: 'risk' });
    expect(computeHealthScore([session('a', [detection])])).toBe(30);
    expect(computeHealthScore([session('a', [risk])])).toBe(65);
  });

  it('weighs a session by its heaviest failure, so a risk does not hide a detection', () => {
    const score = computeHealthScore([
      session('a', [
        failure('IR-1', 'high', { level: 'risk' }),
        failure('IC-1', 'medium', { level: 'detection' })
      ])
    ]);
    // risk: 0.7 * 0.5 = 0.35, detection: 0.35
    expect(score).toBe(65);
  });

  it('weighs a session by its most confident failure, not by how many it has', () => {
    const one = computeHealthScore([
      session('a', [failure('IR-1', 'medium')]),
      session('b', [])
    ]);
    const several = computeHealthScore([
      session('a', [failure('IR-1', 'medium'), failure('IC-1', 'low')]),
      session('b', [])
    ]);
    expect(one).toBe(83);
    expect(several).toBe(one);
  });

  it('weighs low confidence failures less than high ones', () => {
    const low = computeHealthScore([session('a', [failure('IR-1', 'low')])]);
    const high = computeHealthScore([session('a', [failure('IR-1', 'high')])]);
    expect(low).toBeGreaterThan(high as number);
  });

  it('treats a session without the failures field as having none', () => {
    const noField = { ...session('a', []), cognitiveFailures: undefined };
    expect(computeHealthScore([noField])).toBe(100);
  });
});

describe('healthStatus', () => {
  it.each([
    [100, 'Healthy'],
    [80, 'Healthy'],
    [79, 'Fair'],
    [60, 'Fair'],
    [59, 'Weak'],
    [40, 'Weak'],
    [39, 'Critical'],
    [0, 'Critical']
  ])('%i is %s', (score, status) => {
    expect(healthStatus(score)).toBe(status);
  });

  it('is "No data" without a score', () => {
    expect(healthStatus(null)).toBe('No data');
  });
});

describe('buildFailurePatterns', () => {
  const sessions = [
    session('a', [failure('IR-1', 'low'), failure('DC-4', 'high')], {
      timestamp: '100'
    }),
    session('b', [failure('IR-1', 'high')], { timestamp: '300' }),
    session('c', [failure('IR-1', 'medium')], { timestamp: '200' }),
    session('d', [])
  ];
  const patterns = buildFailurePatterns(sessions);

  it('gives one pattern per failure code, with the sessions it impacts', () => {
    expect(patterns.map((p) => [p.code, p.impactedSessionCount])).toEqual([
      ['IR-1', 3],
      ['DC-4', 1]
    ]);
  });

  it('keeps the highest confidence and its reasoning', () => {
    const ir = patterns.find((p) => p.code === 'IR-1');
    expect(ir?.confidence).toBe('high');
    expect(ir?.reasoning).toBe('IR-1 high');
  });

  it('puts the most confident, then the most frequent pattern first', () => {
    const more = buildFailurePatterns([
      session('a', [failure('IC-1', 'high')]),
      session('b', [failure('IR-1', 'high')]),
      session('c', [failure('IR-1', 'high')])
    ]);
    expect(more.map((p) => p.code)).toEqual(['IR-1', 'IC-1']);
  });

  it('takes the level and category from the taxonomy', () => {
    const ir = patterns.find((p) => p.code === 'IR-1');
    const dc = patterns.find((p) => p.code === 'DC-4');
    expect(ir).toMatchObject({
      level: 'individual',
      category: 'Representational',
      agentsInvolved: 1
    });
    expect(dc).toMatchObject({ level: 'dyadic', agentsInvolved: 2 });
  });

  it('counts the agents of a collective failure from the impacted sessions', () => {
    const [cc] = buildFailurePatterns([
      session('a', [failure('CC-3')], { agents: ['a', 'b', 'c', null] })
    ]);
    expect(cc).toMatchObject({ level: 'collective', agentsInvolved: 3 });
  });

  it('only gives the protocol guidance of a failure that has some', () => {
    const responses = Object.fromEntries(
      ['CE-1', 'CR-1', 'DR-1', 'DC-3', 'CC-3', 'CS-1', 'IR-1'].map((code) => [
        code,
        buildFailurePatterns([session('a', [failure(code)])])[0]
          .protocolResponse?.protocol
      ])
    );
    expect(responses).toEqual({
      'CE-1': 'ACCORD',
      'CR-1': 'ACCORD',
      'DR-1': 'ACCORD',
      'DC-3': 'CONCORD',
      'CC-3': 'CONCORD',
      'CS-1': 'CONCORD',
      'IR-1': undefined
    });
    const [unknown] = buildFailurePatterns([session('a', [failure('ZZ-9')])]);
    expect(unknown.protocolResponse).toBeUndefined();
    expect(unknown.category).toBe('Other');
  });

  it('is empty when there is no failure', () => {
    expect(buildFailurePatterns([session('a', [])])).toEqual([]);
  });
});

describe('sessionsWithFailure', () => {
  it('returns the sessions that have the failure, most recent first', () => {
    const found = sessionsWithFailure(
      [
        session('old', [failure('IR-1')], { timestamp: '100' }),
        session('other', [failure('DC-4')], { timestamp: '500' }),
        session('new', [failure('IR-1')], { timestamp: '300' })
      ],
      'IR-1'
    );
    expect(found.map((s) => s.sessionId)).toEqual(['new', 'old']);
  });
});

describe('toImpactedSession', () => {
  it('counts the risks apart from the detections', () => {
    const impacted = toImpactedSession(
      session('a', [
        failure('IR-1', 'high', { level: 'detection' }),
        failure('IC-1', 'low', { level: 'risk' }),
        failure('IC-2', 'medium')
      ])
    );
    expect(impacted).toMatchObject({ detections: 2, risks: 1 });
  });

  it('has no detection and no risk without failures', () => {
    expect(toImpactedSession(session('a', []))).toMatchObject({
      detections: 0,
      risks: 0
    });
  });

  it('keeps the columns of the sessions table and the protocols', () => {
    const impacted = toImpactedSession(
      session('a', [], {
        cognitionProtocols: [
          { protocol: 'ACCORD', enabled: true, activated: false }
        ]
      })
    );
    expect(impacted).toMatchObject({
      sessionId: 'a',
      cost: 0.5,
      tokens: 10,
      duration: 100,
      cognitionProtocols: [
        { protocol: 'ACCORD', enabled: true, activated: false }
      ]
    });
  });
});

describe('buildCognitiveHealth and buildCognitiveHealthDetails', () => {
  it('describes a period without sessions', () => {
    const health = buildCognitiveHealth('app', []);
    expect(health).toMatchObject({ applicationName: 'app', score: 0 });
    expect(health.description).toMatch(/no sessions/i);
    expect(buildCognitiveHealthDetails('app', []).status).toBe('No data');
  });

  it('says so when no failure was detected', () => {
    const health = buildCognitiveHealth('app', [
      session('a', []),
      session('b', [])
    ]);
    expect(health.score).toBe(100);
    expect(health.description).toMatch(
      /No cognitive failure was detected in the 2 sessions/
    );
  });

  it('summarizes the failures found', () => {
    const details = buildCognitiveHealthDetails('app', [
      session('a', [failure('IR-1')]),
      session('b', [failure('IR-1')]),
      session('c', [])
    ]);
    expect(details).toMatchObject({
      applicationName: 'app',
      score: 53,
      status: 'Weak',
      detectedFailurePatterns: 1
    });
    expect(details.totalFailurePatterns).toBeGreaterThan(1);
    expect(details.description).toMatch(/2 of 3 sessions/);
    expect(details.description).toContain('IR-1');
    expect(details.failurePatterns).toHaveLength(1);
  });
});

describe('withSessionTotals', () => {
  it('takes the cost, duration, tokens and LLMs from the session list', () => {
    const [merged] = withSessionTotals(
      [session('a', [failure('IR-1')], { cost: 0, duration: 0, tokens: 0 })],
      [
        {
          sessionId: 'a',
          cost: 0.012,
          duration: 3400,
          tokens: 822,
          llms: ['gpt']
        }
      ]
    );
    expect(merged).toMatchObject({
      cost: 0.012,
      duration: 3400,
      tokens: 822,
      llms: ['gpt']
    });
    expect(merged.cognitiveFailures).toHaveLength(1);
  });

  it('keeps a session that is not in the session list as it is', () => {
    const only = session('a', [], { cost: 0.5 });
    expect(withSessionTotals([only], [])).toEqual([only]);
  });
});
