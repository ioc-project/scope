/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import {
  afterAll,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi
} from 'vitest';

let fetchApplicationsIoC: typeof import('./scopeApi').fetchApplicationsIoC;
let fetchApplicationSessionsSummary: typeof import('./scopeApi').fetchApplicationSessionsSummary;
let fetchSessionTableRows: typeof import('./scopeApi').fetchSessionTableRows;
let fetchCognitiveHealth: typeof import('./scopeApi').fetchCognitiveHealth;
let fetchCognitiveHealthDetails: typeof import('./scopeApi').fetchCognitiveHealthDetails;
let fetchApplicationProtocolImpact: typeof import('./scopeApi').fetchApplicationProtocolImpact;

beforeAll(async () => {
  vi.stubGlobal('window', { restApiUrl: 'http://scope.test/api/v1' });
  ({
    fetchApplicationsIoC,
    fetchApplicationSessionsSummary,
    fetchSessionTableRows,
    fetchCognitiveHealth,
    fetchCognitiveHealthDetails,
    fetchApplicationProtocolImpact
  } = await import('./scopeApi'));
});

describe('protocol impact', () => {
  it('uses the metrics endpoint with encoded application and epoch-zero bounds', async () => {
    const data = {
      applicationName: 'trip/planner',
      metrics: [
        {
          id: 'concord-mean-satisfaction',
          protocol: 'CONCORD',
          name: 'Mean Satisfaction',
          value: 81.5,
          description: null
        }
      ]
    };
    vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(data)));
    expect(
      await fetchApplicationProtocolImpact('trip/planner', 0, 200)
    ).toEqual(data);
    expect(fetch).toHaveBeenCalledExactlyOnceWith(
      'http://scope.test/api/v1/metrics/applications/trip%2Fplanner/protocol-impact?start_time=0&end_time=200'
    );
  });

  it('preserves empty metric lists without manufacturing values or time bounds', async () => {
    const data = { applicationName: 'trip-planner', metrics: [] };
    vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(data)));
    expect(await fetchApplicationProtocolImpact('trip-planner')).toEqual(data);
    expect(fetch).toHaveBeenCalledExactlyOnceWith(
      'http://scope.test/api/v1/metrics/applications/trip-planner/protocol-impact?'
    );
  });

  it('propagates endpoint errors instead of falling back to the legacy route', async () => {
    vi.mocked(fetch).mockResolvedValue(
      new Response('', { status: 500, statusText: 'Internal Server Error' })
    );
    await expect(
      fetchApplicationProtocolImpact('trip-planner')
    ).rejects.toThrow(
      'Failed to fetch the protocol impact: Internal Server Error'
    );
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});

describe('session summaries', () => {
  const summary = {
    sessionId: 's1',
    timestamp: '100',
    cost: 0.125,
    agents: ['planner', null],
    llms: ['model'],
    tokens: 123,
    duration: 2500,
    detections: 0,
    risks: 0,
    metrics: {},
    cognitionProtocols: [
      { protocol: 'L9-CONCORD', enabled: true, activated: false }
    ]
  };

  it('passes the application, date range and optional failure code without paging', async () => {
    vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify([summary])));
    expect(
      await fetchApplicationSessionsSummary('trip/planner', 0, 200, 'IR-1')
    ).toEqual([summary]);
    expect(fetch).toHaveBeenCalledExactlyOnceWith(
      'http://scope.test/api/v1/applications/trip%2Fplanner/sessions-summary?start_time=0&end_time=200&failure_code=IR-1'
    );
  });

  it('uses server-filtered rows and real summary fields while preserving failure counts', async () => {
    vi.mocked(fetch).mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/sessions-summary?')) {
        return new Response(JSON.stringify([summary]));
      }
      if (url.includes('/sessions-with-cognition-protocols?')) {
        return new Response(
          JSON.stringify({
            sessions: [
              {
                ...summary,
                cost: 0,
                tokens: 0,
                duration: 0,
                cognitionProtocols: [],
                cognitiveFailures: [
                  { name: 'CC-3', confidence: 'high' },
                  { name: 'DC-4', confidence: 'medium', level: 'risk' }
                ]
              },
              {
                ...summary,
                sessionId: 'not-returned-by-server',
                cognitiveFailures: [{ name: 'IR-1', confidence: 'high' }]
              }
            ]
          })
        );
      }
      throw new Error(`Unexpected request: ${url}`);
    });
    const rows = await fetchSessionTableRows('trip-planner', 0, 200, 'IR-1');
    expect(rows).toEqual([{ ...summary }]);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(
      vi
        .mocked(fetch)
        .mock.calls.some(([url]) =>
          String(url).includes('sessions_with_stateful_eval')
        )
    ).toBe(false);
  });

  it('keeps sessions with no cognitive reports and does not fabricate protocols', async () => {
    vi.mocked(fetch)
      .mockResolvedValueOnce(
        new Response(JSON.stringify([{ ...summary, cognitionProtocols: [] }]))
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ sessions: [] })));
    expect(await fetchSessionTableRows('trip-planner', 0, 200)).toEqual([
      { ...summary, cognitionProtocols: [], detections: 0, risks: 0, metrics: {} }
    ]);
  });

  it('surfaces summary failures instead of substituting the old session payload', async () => {
    vi.mocked(fetch).mockResolvedValue(
      new Response(null, { status: 500, statusText: 'Internal Server Error' })
    );
    await expect(
      fetchApplicationSessionsSummary('trip-planner', 0, 200)
    ).rejects.toThrow(
      'Failed to fetch the sessions of the application: Internal Server Error'
    );
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn());
});

afterAll(() => {
  vi.unstubAllGlobals();
});

describe('fetchApplicationsIoC', () => {
  it('uses the overview response unchanged, without per-application requests or fabricated scores', async () => {
    const data = {
      applications: [
        {
          applicationName: 'trip-planner',
          displayName: 'Trip Planner',
          detections: 7,
          risks: 11,
          healthScore: 54
        }
      ]
    };
    vi.mocked(fetch).mockResolvedValue(
      new Response(JSON.stringify(data), { status: 200 })
    );

    expect(await fetchApplicationsIoC()).toEqual(data);
    expect(fetch).toHaveBeenCalledExactlyOnceWith(
      'http://scope.test/api/v1/ui/applications-overview'
    );
  });

  describe('cognitive health endpoints', () => {
    const guidance = {
      protocol: 'ACCORD',
      title: 'Guidance from API',
      description: 'API guidance'
    };
    const details = {
      applicationName: 'trip-planner',
      score: 83,
      status: 'Healthy',
      detectedFailurePatterns: 1,
      totalFailurePatterns: 19,
      description: 'API description',
      failurePatterns: [
        {
          code: 'IR-1',
          confidence: 'high',
          agentsInvolved: 1,
          totalAlerts: 17,
          impactedSessionCount: 9,
          whyItHappened: 'Evidence from the backend',
          protocolResponse: guidance
        }
      ]
    };

    it('fetches the overview arc without requesting or calculating session data', async () => {
      const data = {
        applicationName: 'trip/planner',
        score: 83,
        description: 'API description'
      };
      vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(data)));
      expect(await fetchCognitiveHealth('trip/planner', 0, 400)).toEqual(data);
      expect(fetch).toHaveBeenCalledExactlyOnceWith(
        'http://scope.test/api/v1/metrics/applications/trip%2Fplanner/cognitive-health?start_time=0&end_time=400'
      );
    });

    it('keeps API scores, evidence and guidance and adds only UI taxonomy fields', async () => {
      vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify(details)));
      const result = await fetchCognitiveHealthDetails('trip-planner', 0, 400);
      expect(result).toMatchObject({
        ...details,
        failurePatterns: [
          {
            ...details.failurePatterns[0],
            level: 'individual',
            category: 'Representational',
            reasoning: 'Evidence from the backend',
            protocolResponse: guidance
          }
        ]
      });
      expect(fetch).toHaveBeenCalledExactlyOnceWith(
        'http://scope.test/api/v1/metrics/applications/trip-planner/cognitive-health/details?start_time=0&end_time=400'
      );
    });

    it('keeps unknown patterns visible and hides explicitly unconfigured guidance', async () => {
      vi.mocked(fetch).mockResolvedValue(
        new Response(
          JSON.stringify({
            ...details,
            failurePatterns: [
              {
                ...details.failurePatterns[0],
                code: 'ZZ-9',
                protocolResponse: {
                  protocol: 'NONE',
                  title: 'No protocol guidance configured',
                  description: 'Unavailable'
                }
              }
            ]
          })
        )
      );
      const result = await fetchCognitiveHealthDetails('trip-planner');
      expect(result.failurePatterns[0]).toMatchObject({
        code: 'ZZ-9',
        category: 'Other',
        level: 'collective',
        protocolResponse: undefined
      });
      const [url] = vi.mocked(fetch).mock.calls[0];
      expect(new URL(String(url)).searchParams.size).toBe(0);
    });

    it.each(['summary', 'details'])(
      'surfaces %s failures without session-based fallback',
      async (kind) => {
        vi.mocked(fetch).mockResolvedValue(
          new Response(null, {
            status: 500,
            statusText: 'Internal Server Error'
          })
        );
        const call =
          kind === 'summary'
            ? fetchCognitiveHealth
            : fetchCognitiveHealthDetails;
        await expect(call('trip-planner', 0, 400)).rejects.toThrow(
          'Internal Server Error'
        );
        expect(fetch).toHaveBeenCalledTimes(1);
      }
    );
  });

  it('reports failed requests rather than returning mocked application values', async () => {
    vi.mocked(fetch).mockResolvedValue(
      new Response(null, { status: 500, statusText: 'Internal Server Error' })
    );
    await expect(fetchApplicationsIoC()).rejects.toThrow(
      'Failed to fetch applications: Internal Server Error'
    );
  });
});
