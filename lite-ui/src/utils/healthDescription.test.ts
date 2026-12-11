/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { describe, expect, it } from 'vitest';
import { ApplicationSummaryQualityMetric } from '@/types/scope.type';
import { describeHealth, humanizeMetricName } from './healthDescription';

const metric = (
  name: string,
  ...values: number[]
): ApplicationSummaryQualityMetric => ({
  metric_name: name,
  values: values.map((value, index) => [index, value])
});

describe('humanizeMetricName', () => {
  it('splits camel case and keeps acronyms', () => {
    expect(humanizeMetricName('LLMErrorRate')).toBe('LLM error rate');
    expect(humanizeMetricName('AnswerRelevancy')).toBe('Answer relevancy');
    expect(humanizeMetricName('Groundedness')).toBe('Groundedness');
  });
});

describe('describeHealth', () => {
  it('says so when nothing was computed, instead of describing a score', () => {
    expect(describeHealth('quality', 0, [])).toBe(
      'No quality metric was computed for this period.'
    );
    expect(describeHealth('performance', 0, [])).toBe(
      'No performance metric was computed for this period.'
    );
  });

  it('follows the score tier', () => {
    const good = [metric('Groundedness', 0.95), metric('AnswerRelevancy', 0.9)];
    expect(describeHealth('quality', 92, good)).toBe(
      'Responses are grounded, relevant and complete.'
    );
    expect(describeHealth('quality', 60, good)).toMatch(/^Minor gaps/);
    expect(describeHealth('quality', 30, good)).toMatch(/^Quality issues/);
  });

  it('names the quality metrics that weigh the score down, worst first, at most two', () => {
    const metrics = [
      metric('Groundedness', 0.2, 0.4),
      metric('AnswerRelevancy', 0.5),
      metric('IntentRecognitionAccuracy', 0.6),
      metric('ToolUsageAccuracy', 0.95)
    ];
    expect(describeHealth('quality', 60, metrics)).toBe(
      'Minor gaps in relevancy or groundedness. Weakest: Groundedness, Answer relevancy.'
    );
  });

  it('counts the performance metrics the way the score does', () => {
    const metrics = [
      metric('LLMErrorRate', 0.5),
      metric('ToolErrorRate', 0.01),
      metric('WorkflowEfficiency', 0.9),
      metric('CyclesCount', 1),
      metric('Duration', 12000)
    ];
    // 1 - 0.5 = 0.5 and 1 / (1 + 1) = 0.5 are weak; the others, and a metric outside the score, are not.
    expect(describeHealth('performance', 70, metrics)).toBe(
      'Moderate LLM or tool errors observed. Weakest: LLM error rate, Cycles count.'
    );
  });

  it('ignores a metric without a value', () => {
    expect(describeHealth('quality', 90, [metric('Groundedness')])).toBe(
      'Responses are grounded, relevant and complete.'
    );
  });
});
