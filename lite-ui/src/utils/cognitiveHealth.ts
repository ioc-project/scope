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
import {
  CognitiveFailure,
  CognitiveFailureConfidence,
  CognitiveFailureImpactedSession,
  CognitiveFailurePattern,
  CognitiveHealth,
  CognitiveHealthDetails,
  SessionWithCognitionProtocols
} from '@/types/scope.type';

const CONFIDENCE_RANK: Record<CognitiveFailureConfidence, number> = {
  low: 0,
  medium: 1,
  high: 2
};

// How much a failure weighs on the health score, by its confidence. Even a high
// confidence failure does not weigh 1: a session with a failure still partly
// worked, so a run where every session fails stays above 0.
const SEVERITY: Record<CognitiveFailureConfidence, number> = {
  low: 0.1,
  medium: 0.35,
  high: 0.7
};

// A risk is a failure that could happen, not one that did: it weighs half as
// much as a detection of the same confidence.
const RISK_FACTOR = 0.5;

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
  session: SessionWithCognitionProtocols
): CognitiveFailure[] => session.cognitiveFailures ?? [];

const failureWeight = (failure: CognitiveFailure): number =>
  SEVERITY[failure.confidence] * (failure.level === 'risk' ? RISK_FACTOR : 1);

// A session weighs as much as its heaviest failure, not the sum of them.
const sessionWeight = (session: SessionWithCognitionProtocols): number =>
  Math.max(0, ...failuresOf(session).map(failureWeight));

/**
 * Health score, from 100 (no session has a failure) down to 30 when every
 * session has a high confidence detection: 100 minus the average weight of the
 * sessions. A session weighs as much as its heaviest failure: by confidence
 * (low: 0.1, medium: 0.35, high: 0.7), halved for a risk (a failure that could
 * happen) as opposed to a detection (one that did). `null` without sessions.
 */
export const computeHealthScore = (
  sessions: SessionWithCognitionProtocols[]
): number | null => {
  if (sessions.length === 0) {
    return null;
  }
  const weight = sessions.reduce(
    (sum, session) => sum + sessionWeight(session),
    0
  );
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
export const countLevels = (failures: CognitiveFailure[]) => {
  const risks = failures.filter((failure) => failure.level === 'risk').length;
  return { detections: failures.length - risks, risks };
};

export const toImpactedSession = (
  session: SessionWithCognitionProtocols
): CognitiveFailureImpactedSession => ({
  sessionId: session.sessionId,
  timestamp: session.timestamp,
  cost: session.cost,
  agents: session.agents,
  llms: session.llms,
  tokens: session.tokens,
  duration: session.duration,
  cognitionProtocols: session.cognitionProtocols ?? [],
  ...countLevels(failuresOf(session))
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
