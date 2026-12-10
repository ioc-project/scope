/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useQuery } from '@tanstack/react-query';
import {
  StaticTopology,
  ApplicationSummaryMetrics,
  CognitiveHealth,
  CognitiveHealthDetails,
  CognitiveFailureImpactedSession,
  SessionWithCognitionProtocols,
  ApplicationSessions,
  ApplicationProtocolImpact,
  SessionStatefulEval
} from '@/types/scope.type';
import {
  ApplicationsResponse,
  ApplicationsIoCResponse
} from '@/types/scopeApi.type';
import {
  buildCognitiveHealth,
  buildCognitiveHealthDetails,
  sessionsWithFailure,
  toImpactedSession,
  withSessionTotals
} from '@/utils/cognitiveHealth';

const OCE_API_BASE_URL = window.restApiUrl ?? import.meta.env.VITE_REST_API_URL;
// const OCE_API_BASE_URL = 'http://localhost:8000/api/v1';

// const OCE_API_BASE_URL_DEV = 'http://localhost:10000';

const fetchApplications = async (): Promise<ApplicationsResponse> => {
  const response = await fetch(`${OCE_API_BASE_URL}/ui/applications`);

  if (!response.ok) {
    throw new Error(`Failed to fetch applications: ${response.statusText}`);
  }

  const data = await response.json();

  return data;
};

// Mocked applications endpoint: the applications with their `detections` and
// `risks` counts and `healthScore`. Fetches the real applications and adds the
// three fields.
// TODO: replace with a real endpoint (proposed: GET /ui/applications-overview).
const fetchApplicationsIoC = async (): Promise<ApplicationsIoCResponse> => {
  const { applications } = await fetchApplications();

  return {
    applications: applications.map((application) => {
      const hash = hashString(application.applicationName);
      // The health score is the average of the quality, performance and
      // cognitive health scores (mocked here).
      const quality = hash % 101;
      const performance = (hash >>> 4) % 101;
      const cognitiveHealth = (hash >>> 8) % 101;
      return {
        ...application,
        detections: hash % 40,
        risks: (hash >>> 3) % 120,
        healthScore: Math.round((quality + performance + cognitiveHealth) / 3)
      };
    })
  };
};

export const useApplicationsIoC = () => {
  return useQuery<ApplicationsIoCResponse>({
    queryKey: ['applicationsIoC'],
    queryFn: () => fetchApplicationsIoC()
  });
};

const fetchSessionStatefulEval = async (
  sessionId: string
): Promise<SessionStatefulEval> => {
  const response = await fetch(
    `${OCE_API_BASE_URL}/metrics/sessions/${sessionId}`,
    {
      method: 'GET',
      headers: {
        'Content-Type': 'application/json'
      }
    }
  );

  if (!response.ok) {
    throw new Error(
      `Failed to fetch session stateful eval: ${response.statusText}`
    );
  }

  const data = await response.json();

  return data;
};

export const useSessionStatefulEval = (sessionId: string) => {
  return useQuery<SessionStatefulEval>({
    queryKey: ['sessionStatefulEval', sessionId],
    queryFn: () => fetchSessionStatefulEval(sessionId)
  });
};

export const fetchStaticTopology = async (
  applicationId: string
): Promise<StaticTopology> => {
  const response = await fetch(
    `${OCE_API_BASE_URL}/applications/${applicationId}/topology`
  );

  if (!response.ok) {
    throw new Error(`Failed to fetch static topology: ${response.statusText}`);
  }

  const data = await response.json();

  return data;
};

export const useStaticTopology = (applicationId: string) => {
  return useQuery<StaticTopology>({
    queryKey: ['staticTopology', applicationId],
    queryFn: () => fetchStaticTopology(applicationId)
  });
};

export interface AgentToolItem {
  name: string;
  description: string | null;
}

export interface ApplicationAgentTools {
  agent_id: string;
  agent_name: string;
  agent_description: string | null;
  tools: AgentToolItem[];
}

export interface ApplicationAgentToolsResponse {
  application_id: string;
  agents: ApplicationAgentTools[];
}

export const fetchApplicationAgentTools = async (
  applicationId: string
): Promise<ApplicationAgentToolsResponse> => {
  const response = await fetch(
    `${OCE_API_BASE_URL}/applications/${applicationId}/agent-tools`
  );

  if (!response.ok) {
    throw new Error(`Failed to fetch agent tools: ${response.statusText}`);
  }

  return response.json();
};

export const useApplicationAgentTools = (applicationId: string) => {
  return useQuery<ApplicationAgentToolsResponse>({
    queryKey: ['applicationAgentTools', applicationId],
    queryFn: () => fetchApplicationAgentTools(applicationId),
    enabled: !!applicationId
  });
};

export const fetchApplicationSummaryMetrics = async (
  applicationId: string,
  startTime?: number,
  endTime?: number
): Promise<ApplicationSummaryMetrics> => {
  const params = new URLSearchParams();
  if (startTime !== undefined) params.set('start_time', String(startTime));
  if (endTime !== undefined) params.set('end_time', String(endTime));
  const query = params.toString();

  const response = await fetch(
    `${OCE_API_BASE_URL}/metrics/applications/${applicationId}/summary${
      query ? `?${query}` : ''
    }`
  );

  if (!response.ok) {
    throw new Error(
      `Failed to fetch application summary metrics: ${response.statusText}`
    );
  }

  const data = await response.json();

  return { applicationName: applicationId, ...data };
};

export const useApplicationSummaryMetrics = (
  applicationId: string,
  startTime?: number,
  endTime?: number
) => {
  return useQuery<ApplicationSummaryMetrics>({
    queryKey: ['applicationSummaryMetrics', applicationId, startTime, endTime],
    queryFn: () =>
      fetchApplicationSummaryMetrics(applicationId, startTime, endTime)
  });
};

// The sessions of the application with their cognitive failures (the results of
// the failure detection) and Cognition protocols. The cognitive health, its
// failure patterns and the impacted sessions tables are all computed from them.
const fetchApplicationSessionTotals = async (
  applicationId: string,
  startTime: number,
  endTime: number
): Promise<ApplicationSessions> => {
  const params = new URLSearchParams({
    start_time: String(startTime),
    end_time: String(endTime)
  });
  const response = await fetch(
    `${OCE_API_BASE_URL}/applications/${encodeURIComponent(applicationId)}/sessions_with_stateful_eval?${params}`
  );

  if (!response.ok) {
    throw new Error(
      `Failed to fetch the sessions of the application: ${response.statusText}`
    );
  }

  return response.json();
};

const fetchSessionsWithCognition = async (
  applicationId: string,
  startTime: number,
  endTime: number
): Promise<SessionWithCognitionProtocols[]> => {
  const params = new URLSearchParams({
    start_time: String(startTime),
    end_time: String(endTime)
  });
  const [response, totals] = await Promise.all([
    fetch(
      `${OCE_API_BASE_URL}/applications/${encodeURIComponent(applicationId)}/sessions-with-cognition-protocols?${params}`
    ),
    fetchApplicationSessionTotals(applicationId, startTime, endTime)
  ]);

  if (!response.ok) {
    throw new Error(
      `Failed to fetch the cognitive failures of the sessions: ${response.statusText}`
    );
  }

  const data: { sessions?: SessionWithCognitionProtocols[] } =
    await response.json();
  return withSessionTotals(data.sessions ?? [], totals.sessionList ?? []);
};

// One query for the whole cognitive health screen (same key): the page, its
// tables and its statistics share a single request.
export const useSessionsWithCognition = (
  applicationId: string,
  startTime: number,
  endTime: number
) => {
  return useQuery<SessionWithCognitionProtocols[]>({
    queryKey: ['sessionsWithCognition', applicationId, startTime, endTime],
    queryFn: () =>
      fetchSessionsWithCognition(applicationId, startTime, endTime),
    enabled: Boolean(applicationId)
  });
};

export const useCognitiveHealth = (
  applicationId: string,
  startTime: number,
  endTime: number
) => {
  return useQuery<CognitiveHealth>({
    queryKey: ['cognitiveHealth', applicationId, startTime, endTime],
    queryFn: async () =>
      buildCognitiveHealth(
        applicationId,
        await fetchSessionsWithCognition(applicationId, startTime, endTime)
      ),
    enabled: Boolean(applicationId)
  });
};

// Small stable string hash, to derive mocked values from real session ids.
const hashString = (value: string): number => {
  let hash = 0;
  for (let i = 0; i < value.length; i++) {
    hash = (hash * 31 + value.charCodeAt(i)) >>> 0;
  }
  return hash;
};

export const useCognitiveHealthDetails = (
  applicationId: string,
  startTime: number,
  endTime: number
) => {
  return useQuery<CognitiveHealthDetails>({
    queryKey: ['cognitiveHealthDetails', applicationId, startTime, endTime],
    queryFn: async () =>
      buildCognitiveHealthDetails(
        applicationId,
        await fetchSessionsWithCognition(applicationId, startTime, endTime)
      ),
    enabled: Boolean(applicationId)
  });
};

// Sessions of the application, reduced to the columns of the cognitive failure
// sessions tables (detections and risks are the ones of the failure detection).
export const useSessionsIoC = (
  applicationId: string,
  startTime: number,
  endTime: number
) => {
  return useQuery<CognitiveFailureImpactedSession[]>({
    queryKey: ['sessionsIoC', applicationId, startTime, endTime],
    queryFn: async () =>
      (await fetchSessionsWithCognition(applicationId, startTime, endTime)).map(
        toImpactedSession
      ),
    enabled: Boolean(applicationId)
  });
};

// Sessions impacted by a cognitive failure pattern: the sessions that have the
// failure, most recent first, at most `limit`.
export const useSessionsWithCognitiveFailures = (
  applicationId: string,
  startTime: number,
  endTime: number,
  failureCode: string,
  limit: number
) => {
  return useQuery<CognitiveFailureImpactedSession[]>({
    queryKey: [
      'sessionsWithCognitiveFailures',
      applicationId,
      startTime,
      endTime,
      failureCode,
      limit
    ],
    queryFn: async () =>
      sessionsWithFailure(
        await fetchSessionsWithCognition(applicationId, startTime, endTime),
        failureCode
      )
        .slice(0, limit)
        .map(toImpactedSession),
    enabled: Boolean(applicationId)
  });
};

// TODO: replace with a real endpoint once the backend exposes protocol impact.
const fetchApplicationProtocolImpact = async (
  applicationId: string,
  _startTime?: number,
  _endTime?: number
): Promise<ApplicationProtocolImpact> => {
  await new Promise((resolve) => setTimeout(resolve, 300));

  return {
    applicationName: applicationId,
    metrics: [
      {
        id: 'concord-mean-satisfaction',
        protocol: 'CONCORD',
        name: 'Mean Satisfaction',
        value: 26,
        description:
          'Average satisfaction score across sessions where the Concord protocol was active.'
      },
      {
        id: 'concord-score-fairness',
        protocol: 'CONCORD',
        name: 'Score Fairness',
        value: 42,
        description:
          'How evenly satisfaction is distributed between the agents taking part in Concord negotiations.'
      },
      {
        id: 'accord-glossary-uptake',
        protocol: 'ACCORD',
        name: 'Glossary Uptake',
        value: 68,
        description:
          'Share of agents that adopted the shared glossary terms defined by the Accord protocol.'
      },
      {
        id: 'accord-glossary-influence',
        protocol: 'ACCORD',
        name: 'Glossary Influence',
        value: 81,
        description:
          'How much the shared glossary influenced the final outputs of the agents.'
      }
    ]
  };
};

export const useApplicationProtocolImpact = (
  applicationId: string,
  startTime?: number,
  endTime?: number
) => {
  return useQuery<ApplicationProtocolImpact>({
    queryKey: ['applicationProtocolImpact', applicationId, startTime, endTime],
    queryFn: () =>
      fetchApplicationProtocolImpact(applicationId, startTime, endTime)
  });
};
