/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { ApplicationSummaryQualityMetric } from '@/types/scope.type';

export type HealthCategory = 'quality' | 'performance';

// What the score says, by tier (the tiers of `getInsightMessage`).
const TIER_MESSAGES: Record<
  HealthCategory,
  Record<'high' | 'medium' | 'low', string>
> = {
  quality: {
    high: 'Responses are grounded, relevant and complete.',
    medium: 'Minor gaps in relevancy or groundedness.',
    low: 'Quality issues across several metrics.'
  },
  performance: {
    high: 'Low error rates and efficient workflows.',
    medium: 'Moderate LLM or tool errors observed.',
    low: 'High error rates or workflow inefficiencies.'
  }
};

// A metric below this is named as a weak spot.
const WEAK_BELOW = 0.7;
const MAX_WEAK = 2;

const mean = (metric: ApplicationSummaryQualityMetric): number | null => {
  const values = (metric.values ?? []).map(([, value]) => value);
  return values.length
    ? values.reduce((a, b) => a + b, 0) / values.length
    : null;
};

/** How well a metric does, from 0 (bad) to 1 (good), in the way the score counts it. Null: not part of the score. */
const goodness = (
  name: string,
  average: number,
  category: HealthCategory
): number | null => {
  if (category === 'quality') return average;
  switch (name) {
    case 'LLMErrorRate':
    case 'ToolErrorRate':
      return 1 - average;
    case 'WorkflowEfficiency':
      return average;
    case 'CyclesCount':
      return 1 / (1 + average);
    default:
      return null;
  }
};

/** `LLMErrorRate` -> `LLM error rate` */
export const humanizeMetricName = (name: string): string => {
  const words = name
    .replace(/([a-z\d])([A-Z])/g, '$1 $2')
    .replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2')
    .split(' ')
    .map((word, index) =>
      word === word.toUpperCase() || index === 0 ? word : word.toLowerCase()
    );
  return words.join(' ');
};

const tierOf = (score: number): 'high' | 'medium' | 'low' =>
  score >= 85 ? 'high' : score >= 50 ? 'medium' : 'low';

/**
 * One sentence on the quality or the performance of an application, from the metrics behind its score: what the
 * score says and which metrics weigh it down the most.
 */
export const describeHealth = (
  category: HealthCategory,
  score: number,
  metrics: ApplicationSummaryQualityMetric[]
): string => {
  if (metrics.length === 0) {
    return `No ${category} metric was computed for this period.`;
  }
  const weak = metrics
    .map((metric) => {
      const average = mean(metric);
      const value =
        average === null
          ? null
          : goodness(metric.metric_name, average, category);
      return { name: metric.metric_name, value };
    })
    .filter(
      (m): m is { name: string; value: number } =>
        m.value !== null && m.value < WEAK_BELOW
    )
    .sort((a, b) => a.value - b.value)
    .slice(0, MAX_WEAK)
    .map((m) => humanizeMetricName(m.name));

  const message = TIER_MESSAGES[category][tierOf(score)];
  return weak.length ? `${message} Weakest: ${weak.join(', ')}.` : message;
};
