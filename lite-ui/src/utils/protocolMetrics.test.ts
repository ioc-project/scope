import { describe, expect, it } from 'vitest';
import {
  formatProtocolMetricValue,
  protocolMetricLabel
} from './protocolMetrics';

describe('protocol metrics formatting', () => {
  it('labels a metric without its protocol prefix', () => {
    expect(protocolMetricLabel('AccordLockPrecision')).toBe('Lock Precision');
    expect(protocolMetricLabel('ConcordWorstOffSatisfaction')).toBe(
      'Worst Off Satisfaction'
    );
  });

  it('shows yes/no, counts, shares and missing values', () => {
    expect(formatProtocolMetricValue('AccordConverged', 1)).toBe('Yes');
    expect(formatProtocolMetricValue('ConcordScoreFair', 0)).toBe('No');
    expect(formatProtocolMetricValue('ConcordRepairRounds', 4)).toBe('4');
    expect(
      formatProtocolMetricValue('AccordProtocolPromptTokens', 12950000)
    ).toBe((12950000).toLocaleString());
    expect(formatProtocolMetricValue('ConcordMeanSatisfaction', 0.756)).toBe(
      '76%'
    );
    expect(formatProtocolMetricValue('ConcordMeanSatisfaction', null)).toBe(
      'N/A'
    );
  });
});
