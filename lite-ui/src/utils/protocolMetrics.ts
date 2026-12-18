/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

// Metrics whose 0/1 result is a yes/no.
const YES_NO_METRICS = new Set([
  'AccordConverged',
  'AccordFabricatedLock',
  'AccordCanonicalValid',
  'AccordRelayedValid',
  'ConcordCommitted',
  'ConcordReachedEnd',
  'ConcordAllSteps',
  'ConcordUsedAllCandidates',
  'ConcordWorstOffAboveTau',
  'ConcordOutcomeSatisfied',
  'ConcordScoreFair'
]);

// Metrics that count things (tokens, rounds, terms): shown as whole numbers.
const COUNT_METRICS =
  /(Tokens|Rounds|Warnings|Terms|Selected|Agents|Calls)$|PerCall$|AfterMarkMissing$/;

// "AccordLockPrecision" -> "Lock Precision".
export const protocolMetricLabel = (name: string): string =>
  name
    .replace(/^(Accord|Concord)/, '')
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .trim();

export const formatProtocolMetricValue = (
  name: string,
  value: number | null | undefined
): string => {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return 'N/A';
  }
  if (YES_NO_METRICS.has(name)) return value >= 0.5 ? 'Yes' : 'No';
  if (COUNT_METRICS.test(name)) return Math.round(value).toLocaleString();
  if (name.endsWith('Gap')) return value.toFixed(2);
  if (value >= 0 && value <= 1) return `${Math.round(value * 100)}%`;
  return Number.isInteger(value) ? value.toLocaleString() : value.toFixed(2);
};

// Titles of the sections the API groups the metrics in, in display order.
export const PROTOCOL_METRIC_SECTIONS: [string, string][] = [
  ['convergence', 'Convergence'],
  ['contract', 'Contract'],
  ['benefits', 'Benefits'],
  ['cost', 'Cost'],
  ['other', 'Other']
];
