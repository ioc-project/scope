/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

// How the L9 protocols address a cognitive failure, by failure code. This is
// static product guidance, not data of a session: a failure without an entry
// is shown without the "How L9 addresses it" card.

import { CognitiveFailureProtocolResponse } from '@/types/scope.type';

export const COGNITIVE_FAILURE_PROTOCOL_RESPONSES: Record<
  string,
  CognitiveFailureProtocolResponse
> = {
  'IR-1': {
    protocol: 'ACCORD',
    title: 'Lock the shared request',
    description:
      "Accord turns the traveler's request into a shared intent contract so each agent keeps the same destinations, dates, and constraints. The final response is checked against the locked request before it is returned."
  },
  'IC-1': {
    protocol: 'ACCORD',
    title: 'Keep commitments visible',
    description:
      'Accord records each commitment as an open obligation and reminds the agent of it until it is fulfilled or explicitly cancelled.'
  },
  'IE-1': {
    protocol: 'CONCORD',
    title: 'Require evidence for claims',
    description:
      'Concord asks the agent to attach the source of each factual claim and flags answers that are not backed by a tool result.'
  },
  'IC-2': {
    protocol: 'ACCORD',
    title: 'Re-plan on changed context',
    description:
      'Accord detects changes to the locked request and triggers a plan revision before the next step is executed.'
  },
  'DR-1': {
    protocol: 'CONCORD',
    title: 'Share a common vocabulary',
    description:
      'Concord attaches shared definitions to the terms exchanged between agents so that both sides resolve them the same way.'
  },
  'DC-4': {
    protocol: 'CONCORD',
    title: 'Advertise agent capabilities',
    description:
      'Concord keeps a verified capability registry so tasks are delegated to the peer that can actually perform them.'
  },
  'DE-1': {
    protocol: 'CONCORD',
    title: 'Route by knowledge ownership',
    description:
      'Concord tracks which agent owns which knowledge and routes queries, and weighs replies, accordingly.'
  },
  'DC-3': {
    protocol: 'ACCORD',
    title: 'Turn positions into proposals',
    description:
      'Accord requires negotiations to end in an explicit proposal that both agents accept or reject.'
  },
  'CR-1': {
    protocol: 'ACCORD',
    title: 'Agree on the task first',
    description:
      'Accord has the team confirm a single task definition before any agent starts working on it.'
  },
  'CC-2': {
    protocol: 'ACCORD',
    title: 'Hold the goal together',
    description:
      'Accord maintains a shared goal state that every agent reads and updates, so sub-goals stay aligned with the collective goal.'
  },
  'CC-3': {
    protocol: 'CONCORD',
    title: 'Reconcile before committing',
    description:
      'Concord blocks the final answer until conflicts between sub-agent results are resolved or surfaced.'
  },
  'CE-1': {
    protocol: 'CONCORD',
    title: 'Verify as a team',
    description:
      'Concord adds a collective verification step that checks the final output against every agent’s findings.'
  }
};

export const getCognitiveFailureProtocolResponse = (
  code: string
): CognitiveFailureProtocolResponse | undefined =>
  Object.prototype.hasOwnProperty.call(
    COGNITIVE_FAILURE_PROTOCOL_RESPONSES,
    code
  )
    ? COGNITIVE_FAILURE_PROTOCOL_RESPONSES[code]
    : undefined;
