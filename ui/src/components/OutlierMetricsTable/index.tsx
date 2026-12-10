/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useImpactAssessmentSession } from '@/api/scopeApi';
import { OutlierMetric, Unit } from '@/types/scope.type';
import { OutlierMetricsTable } from './OutlierMetricsTable';
import { OutlierDelta } from './types';
import { useMemo } from 'react';
import { metricCatalog, unitSuffix } from '@/common';
import { formatDurationMs, formatTwoDecimals } from '@/utils/stringUtils';
import { formatMetricValue } from '@/utils/metrics';
import { useParams } from 'react-router';
import { useNormalBehaviourReport } from '@/api/scopeApi';

const formatPercent = (value: number) =>
  `${Math.abs(value) >= 10 ? Math.round(value) : value.toFixed(1)}%`;

/**
 * How far the value is from the expected one, as text + arrow direction + tone.
 * - scores (percentage unit, 0..1): percentage points, since a relative % of a
 *   score is misleading (and undefined when the expected score is 0);
 * - other units: relative % of the expected value; when that is 0 there is no
 *   relative change, so the absolute difference is shown instead.
 * Higher is worse for cost, duration and counts, better for scores.
 */
const computeDelta = (
  value: number,
  expected: number,
  unit: Unit
): OutlierDelta | undefined => {
  if (!Number.isFinite(value) || !Number.isFinite(expected)) return undefined;
  const diff = value - expected;
  const sign = diff > 0 ? '+' : diff < 0 ? '-' : '';
  const direction = diff > 0 ? 'up' : diff < 0 ? 'down' : 'flat';
  const higherIsBetter = unit === Unit.Percentage;
  const tone =
    diff === 0 ? 'neutral' : diff > 0 === higherIsBetter ? 'good' : 'bad';

  let text: string;
  if (diff === 0) {
    text = '0%';
  } else if (unit === Unit.Percentage) {
    text = `${sign}${Math.abs(diff * 100).toFixed(1)} pts`;
  } else if (expected !== 0) {
    text = `${sign}${formatPercent(Math.abs(diff / expected) * 100)}`;
  } else {
    text = `${sign}${formatMetricValue(Math.abs(diff), unit)}`;
  }
  return { text, direction, tone };
};

interface OutlierMetricsTableWrapperProps {
  sessionId: string;
  outlierMetrics: OutlierMetric[];
}

export const OutlierMetricsTableWrapper = ({
  sessionId,
  outlierMetrics
}: OutlierMetricsTableWrapperProps) => {
  const { semanticGroup } = useParams();

  const {
    data: impactAssessmentData,
    isLoading: isLoadingImpactAssessment,
    isError: isErrorImpactAssessment
  } = useImpactAssessmentSession(sessionId);

  const {
    data: normalBehaviourReportData,
    isLoading: isLoadingNormalBehaviourReport,
    isError: isErrorNormalBehaviourReport
  } = useNormalBehaviourReport(semanticGroup ?? '');

  const normalBehaviourByMetric = useMemo(() => {
    const map = new Map<string, string>();
    normalBehaviourReportData?.reports.forEach((report) => {
      const metricName = JSON.parse(report.metadata).metric;
      map.set(metricName, report.centroid);
    });
    return map;
  }, [normalBehaviourReportData]);

  // One row per outlier metric of the session. The impact assessment (which
  // agent contributes most) only enriches the rows: when it is missing or does
  // not cover a metric, the row is still shown, just without a contributor.
  const outlierMetricsData = useMemo(
    () =>
      outlierMetrics.map((outlierMetric) => {
        const metricUnit = outlierMetric.value?.unit ?? Unit.Scalar;
        const centroid = normalBehaviourByMetric.get(outlierMetric.metricKey);
        const agents =
          impactAssessmentData?.find(
            (item) => item.metric_name === outlierMetric.metricKey
          )?.agents ?? [];
        const rootContributorAgent = agents.length
          ? agents.reduce((best, agent) =>
              agent.value.value > best.value.value ? agent : best
            ).agent_name
          : '';

        return {
          metricKey: outlierMetric.metricKey,
          metricName:
            metricCatalog[outlierMetric.metricKey as keyof typeof metricCatalog]
              ?.name ?? outlierMetric.metricName,
          metricValue: formatMetricValue(
            outlierMetric.value?.value ?? 0,
            metricUnit
          ),
          delta:
            centroid != null
              ? computeDelta(
                  outlierMetric.value?.value ?? 0,
                  Number(centroid),
                  metricUnit
                )
              : undefined,
          expectedValue:
            centroid != null
              ? formatMetricValue(Number(centroid), metricUnit)
              : '',
          rootContributorAgent
        };
      }),
    [impactAssessmentData, outlierMetrics, normalBehaviourByMetric]
  );

  return (
    <OutlierMetricsTable
      data={outlierMetricsData ?? []}
      isLoading={false}
      isError={isErrorImpactAssessment}
    />
  );
};
