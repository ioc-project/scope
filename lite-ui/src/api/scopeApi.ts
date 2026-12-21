/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  StaticTopology,
  ApplicationSummaryMetrics,
  CognitiveHealth,
  CognitiveHealthDetails,
  CognitiveFailureImpactedSession,
  SessionCognitionProtocols,
  SessionWithCognitionProtocols,
  ApplicationSessions,
  ApplicationProtocolImpact,
  SessionStatefulEval
} from '@/types/scope.type';
import {
  ApplicationsResponse,
  ApplicationsIoCResponse
} from '@/types/scopeApi.type';
import { useTimeRangeStore } from '@/store';
import {
  ApplicationOverview,
  buildApplicationOverview
} from '@/utils/applicationOverview';
import {
  buildCognitiveHealth,
  buildCognitiveHealthDetails,
  sessionsWithFailure,
  forFailure,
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

// The applications with their cognitive detections and risks and their health
// score, computed for the time range of the other pages from what they show:
// the failure detection results of the sessions, and the quality, performance
// and cognitive health scores. A figure that cannot be computed is `null`.
// TODO: a single endpoint (proposed: GET /ui/applications-overview) would save one
// request pair per application.
const fetchApplicationOverview = async (
  applicationId: string,
  startTime: number,
  endTime: number
): Promise<ApplicationOverview> => {
  const [summary, sessions] = await Promise.allSettled([
    fetchApplicationSummaryMetrics(applicationId, startTime, endTime),
    fetchSessionsWithCognition(applicationId, startTime, endTime)
  ]);
  return buildApplicationOverview(
    summary.status === 'fulfilled' ? summary.value : null,
    sessions.status === 'fulfilled' ? sessions.value : null
  );
};

const fetchApplicationsIoC = async (
  startTime: number,
  endTime: number
): Promise<ApplicationsIoCResponse> => {
  const { applications } = await fetchApplications();

  return {
    applications: await Promise.all(
      applications.map(async (application) => ({
        ...application,
        ...(await fetchApplicationOverview(
          application.applicationName,
          startTime,
          endTime
        ))
      }))
    )
  };
};

export const useApplicationsIoC = () => {
  const { startDate, endDate } = useTimeRangeStore();
  const refetchInterval = parseInt(
    import.meta.env.VITE_APPLICATIONS_REFETCH_INTERVAL || '10000'
  );
  return useQuery<ApplicationsIoCResponse>({
    queryKey: ['applicationsIoC', startDate, endDate],
    queryFn: () => fetchApplicationsIoC(startDate, endDate),
    refetchInterval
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
        .map(toImpactedSession)
        .map((session) => forFailure(session, failureCode)),
    enabled: Boolean(applicationId)
  });
};

// What the Cognition protocols bring to the application: their metrics, averaged over its sessions.
const fetchApplicationProtocolImpact = async (
  applicationId: string,
  startTime?: number,
  endTime?: number
): Promise<ApplicationProtocolImpact> => {
  const params = new URLSearchParams();
  if (startTime !== undefined) params.set('start_time', String(startTime));
  if (endTime !== undefined) params.set('end_time', String(endTime));

  const response = await fetch(
    `${OCE_API_BASE_URL}/applications/${encodeURIComponent(applicationId)}/protocol-impact?${params}`
  );

  if (!response.ok) {
    throw new Error(
      `Failed to fetch the protocol impact: ${response.statusText}`
    );
  }

  return response.json();
};

// What the application page needs for the explanation of the benefits of the protocols: whether SCOPE may use the
// Claude of the host (and if not, why), the stored explanation, and the sessions that arrived after it was written.
export interface ProtocolBenefits {
  enabled: boolean;
  reason?: string | null;
  explanation: {
    summary: string;
    text: string;
    // The explanation split by protocol; empty for one written before the split.
    protocols?: Record<string, { summary: string; analysis: string }>;
    generatedAt: string;
    sessions: number;
    model?: string | null;
    turns?: number | null;
    costUsd?: number | null;
  } | null;
  newSessions: number;
}

const CLAUDE_NOT_ENABLED =
  'Claude is not enabled in SCOPE. Set SCOPE_LITE_CLAUDE_EXPLAIN=on in the environment of scope-lite (Claude Code must be installed and logged in) and restart it.';

const protocolBenefitsUrl = (
  applicationId: string,
  startTime?: number,
  endTime?: number
) => {
  const params = new URLSearchParams();
  if (startTime !== undefined) params.set('start_time', String(startTime));
  if (endTime !== undefined) params.set('end_time', String(endTime));
  return `${OCE_API_BASE_URL}/applications/${encodeURIComponent(applicationId)}/protocol-benefits?${params}`;
};

export const useProtocolBenefits = (
  applicationId: string,
  startTime?: number,
  endTime?: number
) => {
  return useQuery<ProtocolBenefits>({
    queryKey: ['protocolBenefits', applicationId, startTime, endTime],
    queryFn: async () => {
      const response = await fetch(
        protocolBenefitsUrl(applicationId, startTime, endTime)
      );
      // Not SCOPE Lite (no such route): Claude cannot be used from here.
      if (!response.ok) {
        return {
          enabled: false,
          reason: CLAUDE_NOT_ENABLED,
          explanation: null,
          newSessions: 0
        };
      }
      return response.json();
    },
    enabled: Boolean(applicationId)
  });
};

// Claude writes the explanation (again): it is stored in the knowledge graph and the page shows the new one.
export const useWriteProtocolBenefits = (
  applicationId: string,
  startTime?: number,
  endTime?: number
) => {
  const queryClient = useQueryClient();
  return useMutation<ProtocolBenefits, Error, void>({
    mutationKey: ['writeProtocolBenefits', applicationId],
    mutationFn: async () => {
      const response = await fetch(
        protocolBenefitsUrl(applicationId, startTime, endTime),
        { method: 'POST' }
      );
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.detail ?? response.statusText);
      }
      return response.json();
    },
    onSuccess: (data) =>
      queryClient.setQueryData(
        ['protocolBenefits', applicationId, startTime, endTime],
        data
      )
  });
};

const fetchSessionCognitionProtocols = async (
  sessionId: string
): Promise<SessionCognitionProtocols> => {
  const response = await fetch(
    `${OCE_API_BASE_URL}/sessions/${encodeURIComponent(sessionId)}/cognition-protocols`
  );

  if (!response.ok) {
    throw new Error(
      `Failed to fetch the Cognition protocols of the session: ${response.statusText}`
    );
  }

  return response.json();
};

// The Cognition protocols of a session: whether each was enabled / activated, and the metrics of those that ran.
export const useSessionCognitionProtocols = (sessionId: string) => {
  return useQuery<SessionCognitionProtocols>({
    queryKey: ['sessionCognitionProtocols', sessionId],
    queryFn: () => fetchSessionCognitionProtocols(sessionId),
    enabled: Boolean(sessionId)
  });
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
