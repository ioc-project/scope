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

beforeAll(async () => {
  vi.stubGlobal('window', { restApiUrl: 'http://scope.test/api/v1' });
  ({
    fetchApplicationsIoC,
    fetchApplicationSessionsSummary,
    fetchSessionTableRows
  } = await import('./scopeApi'));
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
    expect(rows).toEqual([{ ...summary, detections: 1, risks: 1 }]);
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
      { ...summary, cognitionProtocols: [], detections: 0, risks: 0 }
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

  it('reports failed requests rather than returning mocked application values', async () => {
    vi.mocked(fetch).mockResolvedValue(
      new Response(null, { status: 500, statusText: 'Internal Server Error' })
    );
    await expect(fetchApplicationsIoC()).rejects.toThrow(
      'Failed to fetch applications: Internal Server Error'
    );
  });
});
