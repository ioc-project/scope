/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { Stack, Spinner, Typography, Box } from '@open-ui-kit/core';
import { IntervalPicker, SessionsTable } from '@/components';
import { useMemo, useState } from 'react';
import { OutlierSessions } from '../OutlierSessions';
import {
  useAnomalyReport,
  useApplicationSessionsWithStatefulEval,
  useConsistencyReport,
  useImpactAssessmentSemanticGroup,
  useNormalBehaviourReport,
  useNormalBehaviourReportList,
  useSemanticGroups
} from '@/api/scopeApi';
import {
  OutlierSession,
  OutlierMetric,
  Unit,
  Session,
  SessionWithMetrics,
  SessionWithStatefulEval,
  SessionMetric,
  ImpactAssessmentAgent
} from '@/types/scope.type';
import { useNavigate } from 'react-router-dom';
import { PATHS } from '@/routes/routes';
import { parseAnomalyReports } from '@/utils/anomalyReports';
import { metricCatalog } from '@/common';
import { formatMetricValue } from '@/utils/metrics';
import { MetricSelectorDropdown, useMetricSelector } from '../MetricSelector';
import { MetricCard } from './MetricCard';
import { AgentImpactChart } from '../AgentImpactChart';
import { useFeatureFlag } from '@/hooks/useFeatureFlag';
import { useTimeRangeStore } from '@/store';
import { useDebouncedValue } from '@/utils';

function parseMetricName(metadata: string): string {
  return JSON.parse(metadata).metric;
}

function formatConsistencyMean(mean: number | string): string {
  return `${Math.round(Number(mean) * 100)}%`;
}

interface SemanticGroupDetailsProps {
  semanticGroupId: string;
  applicationId: string;
}

export const SemanticGroupDetails = ({
  semanticGroupId,
  applicationId
}: SemanticGroupDetailsProps) => {
  const impactAssessmentEnabled = useFeatureFlag('impact_assessment');

  const store = useTimeRangeStore();
  // Until the user picks a range, use all the sessions of the group.
  const [customRange, setCustomRange] = useState(false);
  const startDate = customRange ? store.startDate : null;
  const endDate = customRange ? store.endDate : null;
  const setStartDate = (value: number) => {
    setCustomRange(true);
    store.setStartDate(value);
  };
  const setEndDate = (value: number) => {
    setCustomRange(true);
    store.setEndDate(value);
  };
  const debouncedStartDate = useDebouncedValue(startDate, 500);
  const debouncedEndDate = useDebouncedValue(endDate, 500);

  const {
    data: anomalyReportData,
    isLoading: anomalyReportLoading,
    error: anomalyReportError
  } = useAnomalyReport(semanticGroupId);

  const {
    data: impactAssessmentSemanticGroupData,
    isLoading: impactAssessmentSemanticGroupLoading,
    error: impactAssessmentSemanticGroupError
  } = useImpactAssessmentSemanticGroup(
    applicationId,
    semanticGroupId,
    impactAssessmentEnabled
  );

  const {
    data: statefulEvalSessionsData,
    isLoading: statefulEvalSessionsLoading,
    error: statefulEvalSessionsError
  } = useApplicationSessionsWithStatefulEval(
    applicationId,
    debouncedStartDate,
    debouncedEndDate,
    true,
    semanticGroupId,
    // Outliers and distributions need every session of the group.
    true
  );

  const {
    data: consistencyReportData,
    isLoading: consistencyReportLoading,
    error: consistencyReportError
  } = useConsistencyReport(semanticGroupId ?? '');

  const metricSelector = useMetricSelector();
  const { selectedMetricKeys } = metricSelector;

  const {
    data: applicationSemanticGroupsData,
    isLoading: applicationSemanticGroupsLoading,
    error: applicationSemanticGroupsError
  } = useSemanticGroups(applicationId);

  const normalBehaviourReportList = useNormalBehaviourReportList(
    applicationSemanticGroupsData?.map((group) => group.id) ?? []
  );

  const {
    data: normalBehaviourReportData,
    isLoading: normalBehaviourReportLoading,
    isError: normalBehaviourReportError
  } = useNormalBehaviourReport(semanticGroupId ?? '');

  const normalBehaviourMetrics = useMemo(() => {
    return (
      normalBehaviourReportData?.reports.map((report) => {
        const metricJSON = JSON.parse(report.metadata);
        const metric = metricJSON.metric;

        return {
          metric: metric,
          centroid: report.centroid
        };
      }) ?? []
    );
  }, [normalBehaviourReportData]);

  const applicationAverageMetrics = useMemo(() => {
    const sums = new Map<string, { total: number; count: number }>();

    for (const query of normalBehaviourReportList) {
      const reports = query.data?.reports;
      if (!reports) continue;

      for (const report of reports) {
        const metricJSON = JSON.parse(report.metadata);
        const metric: string = metricJSON.metric;
        const centroid = Number(report.centroid);
        const entry = sums.get(metric);
        if (entry) {
          entry.total += centroid;
          entry.count += 1;
        } else {
          sums.set(metric, { total: centroid, count: 1 });
        }
      }
    }

    const averages = new Map<string, number>();
    for (const [metric, { total, count }] of sums) {
      averages.set(metric, total / count);
    }
    return averages;
  }, [normalBehaviourReportList]);

  const navigate = useNavigate();

  const statefulEvalSessionsList =
    statefulEvalSessionsData?.sessionList ??
    ([] as SessionWithStatefulEval[] | undefined);

  const outlierSessions = useMemo((): OutlierSession[] => {
    if (!anomalyReportData?.reports || !statefulEvalSessionsList?.length) {
      return [];
    }

    const {
      metricsBySession: outlierSessionIdsWithMetrics,
      layersBySession,
      fusedScores
    } = parseAnomalyReports(anomalyReportData.reports);

    const sessionMetricsMap = new Map<string, SessionMetric[]>();
    for (const session of statefulEvalSessionsList) {
      if (session.session_metrics?.length) {
        sessionMetricsMap.set(session.sessionId, session.session_metrics);
      }
    }

    // Spread (standard deviation) of each metric over the sessions of the group,
    // to tell how far from normal an outlier value really is.
    const spreadByMetric = new Map<string, number>();
    const metricValues = new Map<string, number[]>();
    for (const session of statefulEvalSessionsList) {
      for (const m of session.session_metrics ?? []) {
        if (typeof m.value === 'number' && Number.isFinite(m.value)) {
          metricValues.set(m.name, [...(metricValues.get(m.name) ?? []), m.value]);
        }
      }
    }
    for (const [name, values] of metricValues) {
      const mean = values.reduce((a, b) => a + b, 0) / values.length;
      const variance =
        values.reduce((a, b) => a + (b - mean) ** 2, 0) / values.length;
      spreadByMetric.set(name, Math.sqrt(variance));
    }
    const centroidByMetric = new Map(
      normalBehaviourMetrics.map((m) => [m.metric, Number(m.centroid)])
    );
    // How anomalous a metric value is: its distance to the group's normal
    // behaviour, in standard deviations (0 when it can't be computed).
    const deviation = (metricKey: string, value: number): number => {
      const centroid = centroidByMetric.get(metricKey);
      const spread = spreadByMetric.get(metricKey);
      if (centroid === undefined || !Number.isFinite(centroid) || !spread) {
        return 0;
      }
      return Math.abs(value - centroid) / spread;
    };
    const scores = new Map<string, number>();

    const result: OutlierSession[] = [];

    const outlierSessionIds = new Set([
      ...outlierSessionIdsWithMetrics.keys(),
      ...layersBySession.keys()
    ]);

    for (const sessionId of outlierSessionIds) {
      const outlierMetricNames =
        outlierSessionIdsWithMetrics.get(sessionId) ?? new Set<string>();
      const layers = [...(layersBySession.get(sessionId) ?? [])];
      const sessionMetrics = sessionMetricsMap.get(sessionId);

      const outlierMetrics: OutlierMetric[] = [];

      for (const metricName of outlierMetricNames) {
        const catalogEntry =
          metricCatalog[metricName as keyof typeof metricCatalog];

        if (!catalogEntry) {
          continue;
        }

        const metricData = sessionMetrics?.find((m) => m.name === metricName);

        if (metricData) {
          outlierMetrics.push({
            metricName: catalogEntry.name,
            metricKey: metricName,
            value: {
              value: metricData.value ?? 0,
              unit: catalogEntry.unit
            }
          });
        } else {
          outlierMetrics.push({
            metricName: catalogEntry.name,
            metricKey: metricName,
            value: {
              value: 0,
              unit: catalogEntry.unit
            }
          });
        }
      }

      if (outlierMetrics.length > 0 || layers.length > 0) {
        // The anomaly score of the detection when it has one, else the most
        // extreme metric of the session.
        scores.set(
          sessionId,
          fusedScores.get(sessionId) ??
            Math.max(0, ...outlierMetrics.map((m) => deviation(m.metricKey, m.value.value)))
        );
        result.push({
          sessionId,
          metrics: outlierMetrics,
          layers,
          score: fusedScores.get(sessionId)
        });
      }
    }

    // Most anomalous first; the number of anomalous metrics breaks ties (and
    // is the whole ordering when no deviation can be computed).
    return result.sort(
      (a, b) =>
        (scores.get(b.sessionId) ?? 0) - (scores.get(a.sessionId) ?? 0) ||
        b.metrics.length - a.metrics.length
    );
  }, [anomalyReportData, statefulEvalSessionsList, normalBehaviourMetrics]);

  const sessionsWithMetric = useMemo((): SessionWithMetrics[] => {
    if (!statefulEvalSessionsList) return [];

    return statefulEvalSessionsList
      .filter((session) => session.session_metrics?.length)
      .map((session) => ({
        ...session,
        semanticGroupMetrics: session.session_metrics!.map((m) => ({
          name: m.name,
          value: m.value
        }))
      }));
  }, [statefulEvalSessionsList]);

  const onSessionClick = (session: Session) => {
    navigate(
      PATHS.applicationCollectSession
        .replace(':applicationId', applicationId ?? '')
        .replace(':sessionId', encodeURIComponent(session.sessionId))
    );
  };

  const onOutlierSessionClick = (session: OutlierSession) => {
    navigate(
      PATHS.applicationCollectSession
        .replace(':applicationId', applicationId ?? '')
        .replace(':sessionId', encodeURIComponent(session.sessionId))
    );
  };

  if (
    impactAssessmentSemanticGroupLoading ||
    applicationSemanticGroupsLoading ||
    normalBehaviourReportLoading ||
    consistencyReportLoading ||
    statefulEvalSessionsLoading
  ) {
    return (
      <Stack
        alignItems={'center'}
        justifyContent={'center'}
        sx={{ width: '100%', height: '100%' }}
      >
        <Spinner />
      </Stack>
    );
  }

  return (
    <Stack direction={'column'} gap={'32px'} sx={{ width: '100%' }}>
      <Stack
        direction={'row'}
        justifyContent={'flex-start'}
        alignItems={'flex-start'}
        gap={'12px'}
        sx={{ flexWrap: 'wrap' }}
      >
        <MetricSelectorDropdown {...metricSelector} />
        <IntervalPicker
          startDate={store.startDate}
          endDate={store.endDate}
          setStartDate={setStartDate}
          setEndDate={setEndDate}
        />
      </Stack>
      <Stack direction={'row'} gap={'12px'} sx={{ flexWrap: 'wrap' }}>
        {selectedMetricKeys.map((key) => (
          <MetricCard
            key={key}
            title={metricCatalog[key as keyof typeof metricCatalog].name}
            normalBehavior={formatMetricValue(
              Number(
                normalBehaviourMetrics?.find((m) => m.metric === key)
                  ?.centroid ?? 0
              ),
              metricCatalog[key as keyof typeof metricCatalog].unit
            )}
            applicationAverage={formatMetricValue(
              Number(applicationAverageMetrics.get(key) ?? 0),
              metricCatalog[key as keyof typeof metricCatalog].unit
            )}
            consistency={
              formatConsistencyMean(
                consistencyReportData?.reports?.find(
                  (report) => parseMetricName(report.metadata) === key
                )?.mean ?? 0
              ) ?? 0
            }
            confidence={
              consistencyReportData?.reports?.find(
                (report) => parseMetricName(report.metadata) === key
              )?.confidence_indicator ?? 'High'
            }
            sessionsWithMetric={sessionsWithMetric}
            targetMetricName={key}
            metricUnit={metricCatalog[key as keyof typeof metricCatalog].unit}
            outlierSessionIds={outlierSessions
              .filter((os) =>
                os.metrics.some(
                  (m) =>
                    m.metricName ===
                    metricCatalog[key as keyof typeof metricCatalog].name
                )
              )
              .map((os) => os.sessionId)}
            mostImpactfulAgent={
              impactAssessmentSemanticGroupData
                ?.find((impact) => impact.metric_name === key)
                ?.agents.reduce<
                  ImpactAssessmentAgent | undefined
                >((best, agent) => (!best || agent.value.value > best.value.value ? agent : best), undefined)
                ?.agent_name ?? ''
            }
            mostImpactfulAgentValue={formatMetricValue(
              impactAssessmentSemanticGroupData
                ?.find((impact) => impact.metric_name === key)
                ?.agents.reduce<
                  ImpactAssessmentAgent | undefined
                >((best, agent) => (!best || agent.value.value > best.value.value ? agent : best), undefined)
                ?.value.value ?? 0,
              Unit.Percentage
            )}
          />
        ))}
      </Stack>
      {/* <SemanticGroupNormalBehaviour semanticGroupId={semanticGroupId} selectedMetricKeys={selectedMetricKeys} />

      <SemanticGroupConsistencyReport semanticGroupId={semanticGroupId} selectedMetricKeys={selectedMetricKeys} />

      <ImpactDistribution data={impactAssessmentSemanticGroupData ?? []} title="Agent impact distribution" /> */}
      {impactAssessmentEnabled && !impactAssessmentSemanticGroupError && (
        <AgentImpactChart
          impactAssessmentData={impactAssessmentSemanticGroupData}
          selectedMetricKeys={selectedMetricKeys}
          title="Agent Impact on Semantic Group"
        />
      )}
      <SessionsTable
        title={'Member Sessions'}
        startDate={startDate}
        endDate={endDate}
        onSessionClick={onSessionClick}
        defaultHiddenColumns={['llms', 'tokens', 'status']}
        semanticGroupId={semanticGroupId}
      />
      <OutlierSessions
        title={'Outliers Sessions'}
        startDate={null}
        endDate={null}
        onSessionClick={onOutlierSessionClick}
        data={outlierSessions}
        isLoading={anomalyReportLoading || statefulEvalSessionsLoading}
        isError={
          Boolean(anomalyReportError) || Boolean(statefulEvalSessionsError)
        }
        showDateInterval={false}
        defaultHiddenColumns={['llms', 'tokens', 'status']}
      />
    </Stack>
  );
};
