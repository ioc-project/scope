/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { Stack, Typography, useTheme } from '@mui/material';
import InfoOutlineIcon from '@mui/icons-material/InfoOutline';
import { Spinner } from '@open-ui-kit/core';
import { useApplicationSummaryMetrics, useSessionsIoC } from '@/api/scopeApi';
import { metricCatalog } from '@/common';
import { useTimeRangeStore } from '@/store';
import { ApplicationSummaryQualityMetric } from '@/types/scope.type';
import { useDebouncedValue } from '@/utils';
import { formatMetricValue } from '@/utils/metrics';
import { CustomTooltip } from '../CustomTooltip';

// Keys of the metric catalog shown in each section.
const QUALITY_METRIC_KEYS = [
  'Groundedness',
  'AnswerRelevancy',
  'ResponseCompleteness',
  'ToolUtilizationAccuracy',
  'IntentRecognitionAccuracy'
];
const PERFORMANCE_METRIC_KEYS = [
  'LLMErrorRate',
  'ToolErrorRate',
  'CyclesCount',
  'WorkflowEfficiency'
];

// The average of each metric for the session. The metric points of the
// application summary are one per session, at the timestamp of the session; a
// metric with several points for the session gets their average.
const getSessionAverages = (
  series: ApplicationSummaryQualityMetric[],
  sessionTimestamp: string | undefined
): Record<string, number> => {
  const averages: Record<string, number> = {};
  if (!sessionTimestamp) return averages;

  const key = String(Number(sessionTimestamp));
  for (const metric of series) {
    const values = metric.values
      .filter(([timestamp]) => String(timestamp) === key)
      .map(([, value]) => value);
    if (values.length > 0) {
      averages[metric.metric_name] =
        values.reduce((sum, value) => sum + value, 0) / values.length;
    }
  }
  return averages;
};

interface MetricRowProps {
  metricKey: string;
  average: number | undefined;
}

const MetricRow = ({ metricKey, average }: MetricRowProps) => {
  const theme = useTheme();
  const catalogEntry = metricCatalog[metricKey as keyof typeof metricCatalog];
  if (!catalogEntry) return null;
  return (
    <Stack
      direction={'row'}
      alignItems={'center'}
      gap={'8px'}
      sx={{
        padding: '6px 0',
        '&:not(:last-of-type)': {
          borderBottom: `1px solid ${theme.palette.divider}`
        }
      }}
    >
      <Stack direction={'row'} alignItems={'center'} gap={'4px'} flex={1}>
        <Typography variant={'body2'}>{catalogEntry.name}</Typography>
        <CustomTooltip title={catalogEntry.description}>
          <InfoOutlineIcon sx={{ fontSize: 14, opacity: 0.6 }} />
        </CustomTooltip>
      </Stack>
      <Typography variant={'subtitle2'}>
        {average === undefined
          ? '—'
          : formatMetricValue(average, catalogEntry.unit)}
      </Typography>
    </Stack>
  );
};

interface MetricsSectionProps {
  title: string;
  metricKeys: string[];
  averages: Record<string, number>;
}

const MetricsSection = ({
  title,
  metricKeys,
  averages
}: MetricsSectionProps) => (
  <Stack gap={'4px'} flex={1} minWidth={0}>
    <Typography variant={'h6'}>{title}</Typography>
    {metricKeys.map((key) => (
      <MetricRow key={key} metricKey={key} average={averages[key]} />
    ))}
  </Stack>
);

// The quality and performance metrics of the session, as averages from the
// application summary metrics (the application and the session come from the
// route).
export const SessionMetrics = () => {
  const theme = useTheme();
  const { applicationId = '', sessionId = '' } = useParams();
  const { startDate, endDate } = useTimeRangeStore();
  const debouncedStartDate = useDebouncedValue(startDate, 500);
  const debouncedEndDate = useDebouncedValue(endDate, 500);

  const summaryQuery = useApplicationSummaryMetrics(
    applicationId,
    debouncedStartDate,
    debouncedEndDate
  );
  // The sessions of the application, to get the timestamp of the session.
  const sessionsQuery = useSessionsIoC(
    applicationId,
    debouncedStartDate,
    debouncedEndDate
  );

  const sessionTimestamp = useMemo(
    () =>
      sessionsQuery.data?.find((session) => session.sessionId === sessionId)
        ?.timestamp,
    [sessionsQuery.data, sessionId]
  );
  const qualityAverages = useMemo(
    () =>
      getSessionAverages(summaryQuery.data?.quality ?? [], sessionTimestamp),
    [summaryQuery.data?.quality, sessionTimestamp]
  );
  const performanceAverages = useMemo(
    () =>
      getSessionAverages(
        summaryQuery.data?.performance ?? [],
        sessionTimestamp
      ),
    [summaryQuery.data?.performance, sessionTimestamp]
  );

  if (!applicationId || !sessionId) {
    return null;
  }

  if (summaryQuery.isLoading || sessionsQuery.isLoading) {
    return (
      <Stack
        justifyContent={'center'}
        alignItems={'center'}
        sx={{ width: '100%', minHeight: '100px' }}
      >
        <Spinner />
      </Stack>
    );
  }

  if (summaryQuery.isError) {
    return (
      <Typography variant={'h6'}>Error fetching session metrics</Typography>
    );
  }

  return (
    <Stack
      direction={{ xs: 'column', md: 'row' }}
      gap={'32px'}
      sx={{
        padding: '16px 20px',
        borderRadius: 1.5,
        border: `1px solid ${theme.palette.divider}`,
        backgroundColor: theme.palette.background.paper
      }}
    >
      <MetricsSection
        title={'Quality'}
        metricKeys={QUALITY_METRIC_KEYS}
        averages={qualityAverages}
      />
      <MetricsSection
        title={'Performance'}
        metricKeys={PERFORMANCE_METRIC_KEYS}
        averages={performanceAverages}
      />
    </Stack>
  );
};
