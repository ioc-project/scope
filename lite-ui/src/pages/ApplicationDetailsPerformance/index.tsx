/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useMemo, useState } from 'react';
import { Box, IconButton, Typography, useTheme } from '@mui/material';
import { GaugeChart, Spinner, Stack } from '@open-ui-kit/core';
import FilterListIcon from '@mui/icons-material/FilterList';
import { Link as RouterLink, useParams } from 'react-router-dom';
import {
  DateInterval,
  IntervalPicker,
  MetricChart,
  PageWithTitle,
  SessionsTableIoC,
  SessionWithMetrics
} from '@/components';
import {
  ApplicationLevelMetricCategoryLabels,
  applicationLevelMetrics
} from '@/api/applicationLevelMetrics';
import { useApplicationSummaryMetrics, useSessionsIoC } from '@/api/scopeApi';
import { ApplicationHeader } from '@/components/ApplicationHeader';
import { SessionDetailsDrawer } from '@/components/SessionDetailsDrawer';
import {
  METRIC_CHART_MIN_HEIGHT,
  metricChartGridSx,
  pageGradientBottomSx,
  pageGradientContentSx
} from '@/common/styles';
import { PATHS } from '@/routes/routes.tsx';
import { useTimeRangeStore } from '@/store';
import {
  ApplicationSummaryMetricsValue,
  CognitiveFailureImpactedSession,
  TimelineData,
  Unit
} from '@/types/scope.type';
import { getScoreVariant, useDebouncedValue } from '@/utils';
import { computeOverallPerformance } from '@/utils/metrics';

const METRIC_CATEGORY = 'performance';
// Gauge diameter in px (the open-ui-kit default is 132)
const GAUGE_SIZE = 180;

const apiMetricNameToDefKey: Record<string, string> = {
  LLMErrorRate: 'llmErrorRate',
  ToolErrorRate: 'toolErrorRate',
  CyclesCount: 'cyclesCount',
  WorkflowEfficiency: 'workflowEfficiency'
};

// The session metrics shown as columns of the sessions table.
const SESSION_METRIC_KEYS = Object.keys(apiMetricNameToDefKey);

// Metrics that are plain counts rather than percentages
const scalarMetrics = new Set(['CyclesCount']);

const toTimelineData = (
  values: ApplicationSummaryMetricsValue[],
  apiMetricName: string
): TimelineData[] => {
  const isScalar = scalarMetrics.has(apiMetricName);
  return values.map(([timestamp, pointValue]) => ({
    timestamp: new Date(timestamp * 1000).toISOString(),
    sessionIDs: ['_'],
    value: isScalar
      ? { unit: Unit.Scalar, value: pointValue }
      : { unit: Unit.Percentage, value: Math.round(pointValue) }
  }));
};

const ApplicationDetailsPerformance = () => {
  const { applicationId = '' } = useParams();
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [selectedSession, setSelectedSession] =
    useState<CognitiveFailureImpactedSession | null>(null);
  const theme = useTheme();
  const { startDate, endDate, setStartDate, setEndDate } = useTimeRangeStore();
  const debouncedStartDate = useDebouncedValue(startDate, 500);
  const debouncedEndDate = useDebouncedValue(endDate, 500);

  const {
    data: applicationSummaryMetrics,
    isLoading,
    isError,
    error
  } = useApplicationSummaryMetrics(
    applicationId,
    debouncedStartDate,
    debouncedEndDate
  );

  const overallPerformance = useMemo(
    () =>
      computeOverallPerformance(applicationSummaryMetrics?.performance ?? []),
    [applicationSummaryMetrics?.performance]
  );

  const metricDefs = applicationLevelMetrics[METRIC_CATEGORY];

  const chartDataMap = useMemo(() => {
    const map: Record<string, TimelineData[]> = {};
    for (const metric of applicationSummaryMetrics?.performance ?? []) {
      const defKey =
        apiMetricNameToDefKey[metric.metric_name] ?? metric.metric_name;
      map[defKey] = toTimelineData(metric.values, metric.metric_name);
    }
    return map;
  }, [applicationSummaryMetrics?.performance]);

  const { data: sessions, isLoading: sessionsLoading } = useSessionsIoC(
    applicationId,
    debouncedStartDate,
    debouncedEndDate
  );

  // Join of the sessions with the performance metrics. The metric points of the
  // summary are one per session, at the timestamp of the session. A session
  // with several values for a metric gets their average, one without gets none.
  const sessionsWithMetrics = useMemo<SessionWithMetrics[]>(() => {
    const valuesBySessionTimestamp = new Map<
      string,
      Record<string, number[]>
    >();
    for (const metric of applicationSummaryMetrics?.performance ?? []) {
      for (const [timestamp, value] of metric.values) {
        const key = String(timestamp);
        const byMetric = valuesBySessionTimestamp.get(key) ?? {};
        (byMetric[metric.metric_name] ??= []).push(value);
        valuesBySessionTimestamp.set(key, byMetric);
      }
    }

    return (sessions ?? []).map((session) => {
      const byMetric =
        valuesBySessionTimestamp.get(String(Number(session.timestamp))) ?? {};
      const metrics: SessionWithMetrics['metrics'] = {};
      for (const [name, values] of Object.entries(byMetric)) {
        metrics[name] = values.reduce((sum, v) => sum + v, 0) / values.length;
      }
      return { ...session, metrics };
    });
  }, [sessions, applicationSummaryMetrics?.performance]);

  const applicationDetailsPath = useMemo(
    () =>
      PATHS.application.replace(
        ':applicationId',
        encodeURIComponent(applicationId)
      ),
    [applicationId]
  );

  const renderContent = () => {
    if (isLoading) {
      return (
        <Stack
          alignItems="center"
          justifyContent="center"
          sx={{ width: '100%', height: '100%', minHeight: '100px' }}
        >
          <Spinner />
        </Stack>
      );
    }

    if (isError) {
      return (
        <Stack gap="4px">
          <Typography color="error">
            Failed to load performance metrics.
          </Typography>
          <Typography variant="caption">
            {error instanceof Error ? error.message : ''}
          </Typography>
        </Stack>
      );
    }

    return (
      <Stack direction="column" gap="32px" sx={{ width: '100%' }}>
        <Stack direction="row" gap="32px" alignItems="center">
          <GaugeChart
            data={[
              {
                name: ApplicationLevelMetricCategoryLabels[METRIC_CATEGORY],
                value: overallPerformance
              }
            ]}
            variant={getScoreVariant(overallPerformance)}
            styleProps={{ customWidth: GAUGE_SIZE, customHeight: GAUGE_SIZE }}
          />
        </Stack>

        <Box sx={metricChartGridSx}>
          {Object.entries(metricDefs).map(([key, def]) => (
            <Box key={key} sx={{ minWidth: 0 }}>
              <MetricChart
                data={chartDataMap[key] ?? []}
                metricKey={key}
                metricDef={def}
                chartSuffix=""
                operation={def.operation ?? 'average'}
                chartType="scatter"
                containerSx={{ minHeight: METRIC_CHART_MIN_HEIGHT }}
              />
            </Box>
          ))}
        </Box>
      </Stack>
    );
  };

  return (
    <Box sx={pageGradientBottomSx}>
      <PageWithTitle
        title={
          <ApplicationHeader
            applicationId={applicationId}
            action={
              <IconButton
                size="small"
                aria-label={filtersOpen ? 'Hide filters' : 'Show filters'}
                aria-expanded={filtersOpen}
                aria-controls="performance-filters"
                title={filtersOpen ? 'Hide filters' : 'Show filters'}
                onClick={() => setFiltersOpen((open) => !open)}
              >
                <FilterListIcon fontSize="small" />
              </IconButton>
            }
          >
            <Box id="performance-filters" hidden={!filtersOpen} sx={{ pt: 2 }}>
              <Stack direction="column" gap="4px">
                <IntervalPicker
                  startDate={startDate}
                  endDate={endDate}
                  setStartDate={setStartDate}
                  setEndDate={setEndDate}
                />
                <DateInterval
                  startTime={debouncedStartDate}
                  endTime={debouncedEndDate}
                />
              </Stack>
            </Box>
          </ApplicationHeader>
        }
        showBreadcrumbs={false}
        sx={pageGradientContentSx}
      >
        <Stack direction="column" gap="32px" sx={{ width: '100%' }}>
          <Stack
            direction="row"
            alignItems="center"
            justifyContent="space-between"
          >
            <Typography variant="h5" sx={{ fontWeight: 400 }}>
              {ApplicationLevelMetricCategoryLabels[METRIC_CATEGORY]}
            </Typography>
            <Typography
              component={RouterLink}
              to={applicationDetailsPath}
              variant="body2"
              sx={{
                color: theme.palette.vars.interactivePrimaryDefaultDefault,
                textDecoration: 'none',
                '&:hover': { textDecoration: 'underline' }
              }}
            >
              {'‹ Back'}
            </Typography>
          </Stack>
          {renderContent()}
          <Box sx={{ width: '100%', overflow: 'auto' }}>
            <SessionsTableIoC
              sessions={sessionsWithMetrics}
              isLoading={sessionsLoading || isLoading}
              onSessionClick={setSelectedSession}
              metricKeys={SESSION_METRIC_KEYS}
              startTime={debouncedStartDate}
              endTime={debouncedEndDate}
            />
          </Box>
        </Stack>
      </PageWithTitle>
      <SessionDetailsDrawer
        applicationId={applicationId}
        session={selectedSession}
        onClose={() => setSelectedSession(null)}
        backLabel="Performance"
      />
    </Box>
  );
};

export default ApplicationDetailsPerformance;
