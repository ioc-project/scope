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
  // ACCORD: agreeing on what is asked and what the terms mean before acting.
  'CE-1': {
    protocol: 'ACCORD',
    title: 'Check against the locked contract',
    description:
      'Accord fixes a verifiable objective and its acceptance checks in the locked contract, and a cross-checker verifies the result against them, so a conclusion is not accepted without the evidence the checks ask for.'
  },
  'CR-1': {
    protocol: 'ACCORD',
    title: 'Agree on the task first',
    description:
      'Accord has the team confirm a single task definition before any agent starts working on it.'
  },
  'DR-1': {
    protocol: 'ACCORD',
    title: 'Share a common vocabulary',
    description:
      'Accord pins down the terms the agents exchange in a glossary, so that every agent resolves them the same way.'
  },
  // CONCORD: reaching one outcome that every agent accepts.
  'DC-3': {
    protocol: 'CONCORD',
    title: 'Turn a disagreement into one accepted outcome',
    description:
      'Concord turns the positions of the agents into candidates that every agent scores, repairs the ones that fall short, and commits only an outcome that all of them accept.'
  },
  'CC-3': {
    protocol: 'CONCORD',
    title: 'Reconcile before committing',
    description:
      'Concord blocks the final answer until conflicts between sub-agent results are resolved or surfaced.'
  },
  'CS-1': {
    protocol: 'CONCORD',
    title: 'Score against your own anchors',
    description:
      'Concord has each agent state what it would reject and what it would accept before it sees the others’ proposals, and score every candidate against those anchors, so an agent cannot just echo the group.'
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
