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

beforeAll(async () => {
  vi.stubGlobal('window', { restApiUrl: 'http://scope.test/api/v1' });
  ({ fetchApplicationsIoC } = await import('./scopeApi'));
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
