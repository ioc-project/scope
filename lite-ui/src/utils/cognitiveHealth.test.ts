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
  findingCounts,
  forFailure,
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
  const detection = (code: string) =>
    failure(code, 'high', { level: 'detection' });
  const risk = (code: string) => failure(code, 'low', { level: 'risk' });
  const withTokens = (tokens: number, failures: CognitiveFailure[]) =>
    session('a', failures, { tokens });

  it('is null without sessions', () => {
    expect(computeHealthScore([])).toBeNull();
  });

  it('is 100 when no session has a failure', () => {
    expect(computeHealthScore([session('a', []), session('b', [])])).toBe(100);
  });

  it('is 65 when every short session has one detection', () => {
    expect(computeHealthScore([withTokens(5000, [detection('IR-1')])])).toBe(
      65
    );
    expect(computeHealthScore([withTokens(100, [detection('IR-1')])])).toBe(65);
  });

  it('treats a failure without a level as a detection', () => {
    expect(computeHealthScore([withTokens(100, [failure('IR-1')])])).toBe(65);
  });

  it('falls with each distinct failure, but never reaches 0', () => {
    expect(
      computeHealthScore([
        withTokens(100, [detection('IR-1'), detection('IC-1')])
      ])
    ).toBe(42);
    const many = Array.from({ length: 10 }, (_, i) => detection(`F-${i}`));
    expect(computeHealthScore([withTokens(100, many)])).toBeGreaterThan(0);
  });

  it('counts a failure seen at several calls once', () => {
    expect(
      computeHealthScore([
        withTokens(100, [detection('IR-1'), detection('IR-1')])
      ])
    ).toBe(65);
  });

  it('weighs a risk far less than a detection', () => {
    expect(computeHealthScore([withTokens(100, [risk('IR-1')])])).toBe(96);
    const asRisk = computeHealthScore([withTokens(100, [risk('IR-1')])]);
    const asDetection = computeHealthScore([
      withTokens(100, [detection('IR-1')])
    ]);
    expect(asRisk).toBeGreaterThan(asDetection as number);
  });

  it('counts a code seen as a risk and as a detection as a detection', () => {
    expect(
      computeHealthScore([withTokens(100, [risk('IR-1'), detection('IR-1')])])
    ).toBe(65);
  });

  it('weighs a failure less in a longer session', () => {
    const at = (tokens: number) =>
      computeHealthScore([withTokens(tokens, [detection('IR-1')])]) as number;
    expect(at(50_000)).toBe(87);
    expect(at(500_000)).toBe(96);
    expect(at(50_000)).toBeGreaterThan(at(5000));
    expect(at(500_000)).toBeGreaterThan(at(50_000));
  });

  it('averages the health of the sessions', () => {
    expect(
      computeHealthScore([
        withTokens(100, [detection('IR-1')]),
        withTokens(100, [])
      ])
    ).toBe(83);
  });

  it('treats a session without failures or tokens as short and clean', () => {
    const noField = { ...session('a', []), cognitiveFailures: undefined };
    expect(computeHealthScore([noField])).toBe(100);
    const noTokens = {
      ...session('a', [detection('IR-1')]),
      tokens: undefined
    };
    expect(
      computeHealthScore([noTokens as unknown as SessionWithCognitionProtocols])
    ).toBe(65);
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

  it('keeps each failure with its own explanation', () => {
    const impacted = toImpactedSession(
      session('a', [
        failure('IC-1', 'low', { level: 'risk', reasoning: 'could drift' }),
        failure('IR-1', 'high', { level: 'detection', reasoning: 'forgot it' })
      ])
    );
    expect(impacted.failures.map((f) => [f.name, f.reasoning])).toEqual([
      ['IC-1', 'could drift'],
      ['IR-1', 'forgot it']
    ]);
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

describe('finding counts of a failure pattern', () => {
  it('adds up the detections and risks of the failure in every impacted session', () => {
    const [ir, dc] = buildFailurePatterns([
      session('a', [
        failure('IR-1', 'high', {
          level: 'detection',
          detections: 5,
          risks: 4
        }),
        failure('DC-4', 'high', { level: 'detection', detections: 1, risks: 0 })
      ]),
      session('b', [
        failure('IR-1', 'low', { level: 'risk', detections: 0, risks: 2 })
      ])
    ]);
    expect(ir).toMatchObject({ code: 'IR-1', detections: 5, risks: 6 });
    expect(dc).toMatchObject({ code: 'DC-4', detections: 1, risks: 0 });
  });

  it('takes a failure the API did not count as one detection or one risk', () => {
    expect(findingCounts(failure('IR-1'))).toEqual({ detections: 1, risks: 0 });
    expect(findingCounts(failure('IR-1', 'low', { level: 'risk' }))).toEqual({
      detections: 0,
      risks: 1
    });
    expect(
      findingCounts(failure('IR-1', 'high', { detections: 0, risks: 3 }))
    ).toEqual({ detections: 0, risks: 3 });
  });
});

describe('forFailure', () => {
  const impacted = toImpactedSession(
    session('a', [
      failure('IR-1', 'high', { level: 'detection' }),
      failure('IR-1', 'low', { level: 'risk' }),
      failure('IC-1', 'high', { level: 'detection' }),
      failure('DC-4', 'high', { level: 'detection' })
    ])
  );

  it('counts the detections and risks of the failure only', () => {
    expect(impacted).toMatchObject({ detections: 3, risks: 1 });
    expect(forFailure(impacted, 'IR-1')).toMatchObject({
      detections: 1,
      risks: 1
    });
    expect(forFailure(impacted, 'DC-4')).toMatchObject({
      detections: 1,
      risks: 0
    });
  });

  it('counts every finding of the failure, as the API counts them', () => {
    const counted = toImpactedSession(
      session('a', [
        failure('CE-1', 'high', {
          level: 'detection',
          detections: 5,
          risks: 4
        }),
        failure('IR-1', 'high', { level: 'detection', detections: 1, risks: 0 })
      ])
    );
    expect(forFailure(counted, 'CE-1')).toMatchObject({
      detections: 5,
      risks: 4
    });
  });

  it('keeps all the failures of the session', () => {
    expect(forFailure(impacted, 'IR-1').failures).toHaveLength(4);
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
      score: 77,
      status: 'Fair',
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
