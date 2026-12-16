/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

// Cognitive health of an application, computed from the cognitive failures that
// the backend reports for each of its sessions (the failure detection results).

import {
  COGNITIVE_FAILURE_TAXONOMY,
  getCognitiveFailureLocus,
  getCognitiveFailureTaxonomy
} from '@/common/cognitiveFailureTaxonomy';
import { getCognitiveFailureProtocolResponse } from '@/common/cognitiveProtocolResponses';
import { CognitiveHealthDetailsResponse } from '@/types/scopeApi.type';
import {
  CognitiveFailure,
  CognitiveFailureConfidence,
  CognitiveFailureImpactedSession,
  CognitiveFailurePattern,
  CognitiveHealth,
  CognitiveHealthDetails,
  SessionSummary,
  SessionWithCognitionProtocols
} from '@/types/scope.type';

const CONFIDENCE_RANK: Record<CognitiveFailureConfidence, number> = {
  low: 0,
  medium: 1,
  high: 2
};

export const withCognitiveHealthTaxonomy = (
  details: CognitiveHealthDetailsResponse
): CognitiveHealthDetails => ({
  ...details,
  failurePatterns: details.failurePatterns.map((pattern) => ({
    ...pattern,
    level: getCognitiveFailureLocus(pattern.code),
    category: getCognitiveFailureTaxonomy(pattern.code)?.function ?? 'Other',
    confidence: 'high',
    agentsInvolved: 0,
    totalAlerts: 0,
    protocolResponse:
      pattern.protocolResponse.protocol === 'NONE'
        ? undefined
        : pattern.protocolResponse
  }))
});

// How much a session weighs on the health score, by the confidence of its most
// confident failure: a session without any failure weighs nothing.
const SEVERITY: Record<CognitiveFailureConfidence, number> = {
  low: 1 / 3,
  medium: 2 / 3,
  high: 1
};

// Lowest score of each status.
const STATUSES: { minScore: number; status: string }[] = [
  { minScore: 80, status: 'Healthy' },
  { minScore: 60, status: 'Fair' },
  { minScore: 40, status: 'Weak' },
  { minScore: 0, status: 'Critical' }
];

const NO_DATA_STATUS = 'No data';

// The failures of the failure map: the ones the application can be checked for.
export const TOTAL_FAILURE_PATTERNS = Object.values(
  COGNITIVE_FAILURE_TAXONOMY
).filter((entry) => entry.function !== undefined).length;

const failuresOf = (
  session: Pick<SessionWithCognitionProtocols, 'cognitiveFailures'>
): CognitiveFailure[] => session.cognitiveFailures ?? [];

const topConfidence = (failures: CognitiveFailure[]) =>
  failures.reduce<CognitiveFailureConfidence | null>(
    (top, failure) =>
      top === null || CONFIDENCE_RANK[failure.confidence] > CONFIDENCE_RANK[top]
        ? failure.confidence
        : top,
    null
  );

/**
 * Health score, from 0 (every session has a high confidence failure) to 100 (no
 * session has a failure): 100 minus the average weight of the sessions, a
 * session weighing by the confidence of its most confident failure (low: 1/3,
 * medium: 2/3, high: 1). `null` without sessions.
 */
export const computeHealthScore = (
  sessions: SessionWithCognitionProtocols[]
): number | null => {
  if (sessions.length === 0) {
    return null;
  }
  const weight = sessions.reduce((sum, session) => {
    const top = topConfidence(failuresOf(session));
    return sum + (top === null ? 0 : SEVERITY[top]);
  }, 0);
  return Math.round(100 * (1 - weight / sessions.length));
};

export const healthStatus = (score: number | null): string =>
  score === null
    ? NO_DATA_STATUS
    : (
        STATUSES.find((s) => score >= s.minScore) ??
        STATUSES[STATUSES.length - 1]
      ).status;

/**
 * The cognition endpoint does not compute the cost and the duration of a session
 * (it returns 0 for both): they, the tokens and the LLMs come from the session
 * list of the application. A session missing from `totals` keeps its own values.
 */
export const withSessionTotals = (
  sessions: SessionWithCognitionProtocols[],
  totals: Pick<
    SessionWithCognitionProtocols,
    'sessionId' | 'cost' | 'duration' | 'tokens' | 'llms'
  >[]
): SessionWithCognitionProtocols[] => {
  const byId = new Map(totals.map((total) => [total.sessionId, total]));
  return sessions.map((session) => {
    const total = byId.get(session.sessionId);
    return total
      ? {
          ...session,
          cost: total.cost,
          duration: total.duration,
          tokens: total.tokens,
          llms: total.llms
        }
      : session;
  });
};

// Detections are the failures that happened, risks the ones that could. A
// failure without a level (not from a rule-based detector) is a detection.
const countLevels = (failures: CognitiveFailure[]) => {
  const risks = failures.filter((failure) => failure.level === 'risk').length;
  return { detections: failures.length - risks, risks };
};

export const toImpactedSession = (
  session: SessionSummary &
    Pick<SessionWithCognitionProtocols, 'cognitiveFailures'>
): CognitiveFailureImpactedSession => ({
  sessionId: session.sessionId,
  timestamp: session.timestamp,
  cost: session.cost,
  agents: session.agents,
  llms: session.llms,
  tokens: session.tokens,
  duration: session.duration,
  cognitionProtocols: session.cognitionProtocols ?? [],
  detections: session.detections ?? countLevels(failuresOf(session)).detections,
  risks: session.risks ?? countLevels(failuresOf(session)).risks,
  metrics: session.metrics ?? {}
});

// Most recent first.
const byTimestampDesc = (
  a: SessionWithCognitionProtocols,
  b: SessionWithCognitionProtocols
) => Number(b.timestamp) - Number(a.timestamp);

/** The sessions that have the failure `code`, most recent first. */
export const sessionsWithFailure = (
  sessions: SessionWithCognitionProtocols[],
  code: string
): SessionWithCognitionProtocols[] =>
  sessions
    .filter((session) =>
      failuresOf(session).some((failure) => failure.name === code)
    )
    .sort(byTimestampDesc);

const distinctAgents = (session: SessionWithCognitionProtocols) =>
  new Set((session.agents ?? []).filter(Boolean)).size;

const buildPattern = (
  code: string,
  impacted: SessionWithCognitionProtocols[]
): CognitiveFailurePattern => {
  // The most confident report of the failure; the most recent session wins a tie.
  let confidence: CognitiveFailureConfidence = 'low';
  let reasoning = '';
  let best = -1;
  for (const session of impacted) {
    for (const failure of failuresOf(session)) {
      if (failure.name === code && CONFIDENCE_RANK[failure.confidence] > best) {
        best = CONFIDENCE_RANK[failure.confidence];
        confidence = failure.confidence;
        reasoning = failure.reasoning;
      }
    }
  }

  const level = getCognitiveFailureLocus(code);
  return {
    code,
    level,
    category: getCognitiveFailureTaxonomy(code)?.function ?? 'Other',
    confidence,
    agentsInvolved:
      level === 'individual'
        ? 1
        : level === 'dyadic'
          ? 2
          : Math.max(2, ...impacted.map(distinctAgents)),
    // A failure seen at several calls of a session is reported once.
    totalAlerts: impacted.length,
    reasoning,
    protocolResponse: getCognitiveFailureProtocolResponse(code),
    impactedSessionCount: impacted.length
  };
};

/** The failure patterns found in the sessions, the most serious first. */
export const buildFailurePatterns = (
  sessions: SessionWithCognitionProtocols[]
): CognitiveFailurePattern[] => {
  const codes = new Set(
    sessions.flatMap((session) => failuresOf(session).map((f) => f.name))
  );
  return [...codes]
    .map((code) => buildPattern(code, sessionsWithFailure(sessions, code)))
    .sort(
      (a, b) =>
        CONFIDENCE_RANK[b.confidence] - CONFIDENCE_RANK[a.confidence] ||
        b.impactedSessionCount - a.impactedSessionCount ||
        a.code.localeCompare(b.code)
    );
};

const describe = (
  sessionCount: number,
  impactedCount: number,
  patterns: CognitiveFailurePattern[]
): string => {
  if (sessionCount === 0) {
    return 'There are no sessions in this period.';
  }
  if (impactedCount === 0) {
    return `No cognitive failure was detected in the ${sessionCount} sessions of this period.`;
  }
  const top = patterns[0];
  const title = getCognitiveFailureTaxonomy(top.code)?.title ?? top.code;
  return (
    `${impactedCount} of ${sessionCount} sessions have a cognitive failure. ` +
    `The most serious pattern is ${title} (${top.code}), seen in ` +
    `${top.impactedSessionCount} ${top.impactedSessionCount === 1 ? 'session' : 'sessions'}.`
  );
};

const impactedCountOf = (sessions: SessionWithCognitionProtocols[]) =>
  sessions.filter((session) => failuresOf(session).length > 0).length;

export const buildCognitiveHealth = (
  applicationName: string,
  sessions: SessionWithCognitionProtocols[]
): CognitiveHealth => {
  const patterns = buildFailurePatterns(sessions);
  return {
    applicationName,
    score: computeHealthScore(sessions) ?? 0,
    description: describe(sessions.length, impactedCountOf(sessions), patterns)
  };
};

export const buildCognitiveHealthDetails = (
  applicationName: string,
  sessions: SessionWithCognitionProtocols[]
): CognitiveHealthDetails => {
  const patterns = buildFailurePatterns(sessions);
  const score = computeHealthScore(sessions);
  return {
    applicationName,
    score: score ?? 0,
    status: healthStatus(score),
    detectedFailurePatterns: patterns.length,
    totalFailurePatterns: TOTAL_FAILURE_PATTERNS,
    description: describe(sessions.length, impactedCountOf(sessions), patterns),
    failurePatterns: patterns
  };
};
