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
  SessionSummary,
  SessionWithCognitionProtocols,
  ApplicationProtocolImpact,
  SessionStatefulEval
} from '@/types/scope.type';
import {
  ApplicationsIoCResponse,
  CognitiveHealthDetailsResponse
} from '@/types/scopeApi.type';
import {
  withCognitiveHealthTaxonomy,
  toImpactedSession,
  withSessionTotals
} from '@/utils/cognitiveHealth';

const OCE_API_BASE_URL = window.restApiUrl ?? import.meta.env.VITE_REST_API_URL;
// const OCE_API_BASE_URL = 'http://localhost:8000/api/v1';

// const OCE_API_BASE_URL_DEV = 'http://localhost:10000';

export const fetchApplicationsIoC =
  async (): Promise<ApplicationsIoCResponse> => {
    const response = await fetch(
      `${OCE_API_BASE_URL}/ui/applications-overview`
    );

    if (!response.ok) {
      throw new Error(`Failed to fetch applications: ${response.statusText}`);
    }

    const data = await response.json();

    return data;
  };

export const useApplicationsIoC = () => {
  return useQuery<ApplicationsIoCResponse>({
    queryKey: ['applicationsIoC'],
    queryFn: () => fetchApplicationsIoC()
  });
};

// The name to show for an application: its display name, or the id (what the URL carries).
export const useApplicationDisplayName = (applicationId: string): string => {
  const { data } = useApplicationsIoC();
  return (
    data?.applications.find(
      (application) => application.applicationName === applicationId
    )?.displayName || applicationId
  );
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

export const fetchApplicationSessionsSummary = async (
  applicationId: string,
  startTime: number,
  endTime: number,
  failureCode?: string,
  sessionId?: string
): Promise<SessionSummary[]> => {
  const params = new URLSearchParams({
    start_time: String(startTime),
    end_time: String(endTime)
  });
  if (failureCode !== undefined) params.set('failure_code', failureCode);
  if (sessionId !== undefined) params.set('session_id', sessionId);
  const response = await fetch(
    `${OCE_API_BASE_URL}/applications/${encodeURIComponent(applicationId)}/sessions-summary?${params}`
  );

  if (!response.ok) {
    throw new Error(
      `Failed to fetch the sessions of the application: ${response.statusText}`
    );
  }

  return response.json();
};

const fetchCognitiveSessions = async (
  applicationId: string,
  startTime: number,
  endTime: number
): Promise<SessionWithCognitionProtocols[]> => {
  const params = new URLSearchParams({
    start_time: String(startTime),
    end_time: String(endTime)
  });
  const response = await fetch(
    `${OCE_API_BASE_URL}/applications/${encodeURIComponent(applicationId)}/sessions-with-cognition-protocols?${params}`
  );

  if (!response.ok) {
    throw new Error(
      `Failed to fetch the cognitive failures of the sessions: ${response.statusText}`
    );
  }

  const data: { sessions?: SessionWithCognitionProtocols[] } =
    await response.json();
  return data.sessions ?? [];
};

const fetchSessionsWithCognition = async (
  applicationId: string,
  startTime: number,
  endTime: number
): Promise<SessionWithCognitionProtocols[]> => {
  const [sessions, summaries] = await Promise.all([
    fetchCognitiveSessions(applicationId, startTime, endTime),
    fetchApplicationSessionsSummary(applicationId, startTime, endTime)
  ]);
  return withSessionTotals(sessions, summaries);
};

// Keep the detection/risk columns from real failure reports; row membership,
// session totals and protocol statuses come from the summary endpoint.
export const fetchSessionTableRows = async (
  applicationId: string,
  startTime: number,
  endTime: number,
  failureCode?: string
): Promise<CognitiveFailureImpactedSession[]> => {
  const [summaries, sessions] = await Promise.all([
    fetchApplicationSessionsSummary(
      applicationId,
      startTime,
      endTime,
      failureCode
    ),
    fetchCognitiveSessions(applicationId, startTime, endTime)
  ]);
  const byId = new Map(sessions.map((session) => [session.sessionId, session]));
  return summaries.map((summary) =>
    toImpactedSession({
      ...summary,
      cognitiveFailures: byId.get(summary.sessionId)?.cognitiveFailures
    })
  );
};

// The cognitive health page and its comparisons share this query.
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

export const fetchCognitiveHealth = async (
  applicationId: string,
  startTime?: number,
  endTime?: number
): Promise<CognitiveHealth> => {
  const params = new URLSearchParams();
  if (startTime !== undefined) params.set('start_time', String(startTime));
  if (endTime !== undefined) params.set('end_time', String(endTime));
  const response = await fetch(
    `${OCE_API_BASE_URL}/metrics/applications/${encodeURIComponent(applicationId)}/cognitive-health?${params}`
  );
  if (!response.ok) {
    throw new Error(`Failed to fetch cognitive health: ${response.statusText}`);
  }
  return response.json();
};

export const fetchCognitiveHealthDetails = async (
  applicationId: string,
  startTime?: number,
  endTime?: number
): Promise<CognitiveHealthDetails> => {
  const params = new URLSearchParams();
  if (startTime !== undefined) params.set('start_time', String(startTime));
  if (endTime !== undefined) params.set('end_time', String(endTime));
  const response = await fetch(
    `${OCE_API_BASE_URL}/metrics/applications/${encodeURIComponent(applicationId)}/cognitive-health/details?${params}`
  );
  if (!response.ok) {
    throw new Error(
      `Failed to fetch cognitive health details: ${response.statusText}`
    );
  }
  const data: CognitiveHealthDetailsResponse = await response.json();
  return withCognitiveHealthTaxonomy(data);
};

export const useCognitiveHealth = (
  applicationId: string,
  startTime: number,
  endTime: number
) => {
  return useQuery<CognitiveHealth>({
    queryKey: ['cognitiveHealth', applicationId, startTime, endTime],
    queryFn: () => fetchCognitiveHealth(applicationId, startTime, endTime),
    enabled: Boolean(applicationId)
  });
};

export const useCognitiveHealthDetails = (
  applicationId: string,
  startTime: number,
  endTime: number
) => {
  return useQuery<CognitiveHealthDetails>({
    queryKey: ['cognitiveHealthDetails', applicationId, startTime, endTime],
    queryFn: () =>
      fetchCognitiveHealthDetails(applicationId, startTime, endTime),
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
    queryFn: () => fetchSessionTableRows(applicationId, startTime, endTime),
    enabled: Boolean(applicationId)
  });
};

// Membership is filtered by the backend; table sorting/pagination stay local.
export const useSessionsWithCognitiveFailures = (
  applicationId: string,
  startTime: number,
  endTime: number,
  failureCode: string
) => {
  return useQuery<CognitiveFailureImpactedSession[]>({
    queryKey: [
      'sessionsWithCognitiveFailures',
      applicationId,
      startTime,
      endTime,
      failureCode
    ],
    queryFn: () =>
      fetchSessionTableRows(applicationId, startTime, endTime, failureCode),
    enabled: Boolean(applicationId)
  });
};

// What the Cognition protocols bring to the application: their metrics, averaged over its sessions.
export const fetchApplicationProtocolImpact = async (
  applicationId: string,
  startTime?: number,
  endTime?: number
): Promise<ApplicationProtocolImpact> => {
  const params = new URLSearchParams();
  if (startTime !== undefined) params.set('start_time', String(startTime));
  if (endTime !== undefined) params.set('end_time', String(endTime));

  const response = await fetch(
    `${OCE_API_BASE_URL}/metrics/applications/${encodeURIComponent(applicationId)}/protocol-impact?${params}`
  );

  if (!response.ok) {
    throw new Error(
      `Failed to fetch the protocol impact: ${response.statusText}`
    );
  }

  return response.json();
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
