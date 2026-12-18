/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { Stack, Typography, useTheme } from '@mui/material';
import { Spinner } from '@open-ui-kit/core';
import InfoOutlineIcon from '@mui/icons-material/InfoOutline';
import { useApplicationProtocolImpact } from '@/api/scopeApi';
import { useTimeRangeStore } from '@/store';
import { ProtocolImpactMetric } from '@/types/scope.type';
import { useDebouncedValue } from '@/utils';
import { getHealthScoreColor } from '@/utils/metrics';
import { CustomTooltip } from '../CustomTooltip';
import { LegacyBenefitText, ProtocolBenefitText } from '../ProtocolBenefits';
import { SegmentedBar } from '../SegmentedBar';

export interface ApplicationProtocolImpactProps {
  applicationId: string;
}

export const ApplicationProtocolImpact = ({
  applicationId
}: ApplicationProtocolImpactProps) => {
  const theme = useTheme();
  const { startDate, endDate } = useTimeRangeStore();
  const debouncedStartDate = useDebouncedValue(startDate, 500);
  const debouncedEndDate = useDebouncedValue(endDate, 500);

  const { data, isLoading } = useApplicationProtocolImpact(
    applicationId,
    debouncedStartDate,
    debouncedEndDate
  );

  if (isLoading) {
    return (
      <Stack
        alignItems="center"
        justifyContent="center"
        sx={{ width: '100%', minHeight: 100 }}
      >
        <Spinner />
      </Stack>
    );
  }

  const metrics = data?.metrics ?? [];
  const counts = data?.protocols ?? [];
  const totalSessions = data?.totalSessions ?? 0;

  // One box per protocol: the ones with sessions, then the ones that only have metrics.
  const names = [
    ...new Set([
      ...counts.map((c) => c.protocol),
      ...metrics.map((m) => m.protocol)
    ])
  ].sort();

  if (names.length === 0) {
    return (
      <Stack
        sx={{
          width: '100%',
          padding: '16px 20px',
          borderRadius: 1.5,
          border: `1px solid ${theme.palette.divider}`,
          backgroundColor: theme.palette.background.paper
        }}
      >
        <Typography
          variant="body2"
          sx={{ color: theme.palette.vars.baseTextMedium }}
        >
          No session with the Cognition protocols enabled.
        </Typography>
      </Stack>
    );
  }

  return (
    <Stack
      gap="12px"
      sx={{
        width: '100%',
        padding: '16px 20px',
        borderRadius: 1.5,
        border: `1px solid ${theme.palette.divider}`,
        backgroundColor: theme.palette.background.paper
      }}
    >
      <LegacyBenefitText applicationId={applicationId} />
      <Stack direction={{ xs: 'column', md: 'row' }} gap="32px">
        {names.map((name) => {
          const count = counts.find((c) => c.protocol === name);
          const protocolMetrics = metrics.filter((m) => m.protocol === name);
          return (
            <Stack key={name} gap="4px" flex={1} minWidth={0}>
              <Stack direction="row" alignItems="baseline" gap="12px">
                <Typography variant="h6">{name}</Typography>
                {count && (
                  <Typography
                    variant="body2"
                    sx={{ color: theme.palette.vars.baseTextMedium }}
                  >
                    {`activated in ${count.activated}/${totalSessions} ${
                      totalSessions === 1 ? 'session' : 'sessions'
                    } · enabled in ${count.enabled}/${totalSessions}`}
                  </Typography>
                )}
              </Stack>
              <ProtocolBenefitText
                applicationId={applicationId}
                protocol={name}
              />
              {protocolMetrics.length === 0 ? (
                <Typography
                  variant="body2"
                  sx={{ color: theme.palette.vars.baseTextMedium }}
                >
                  No metric computed yet.
                </Typography>
              ) : (
                protocolMetrics.map((metric) => (
                  <MetricRow key={metric.id} metric={metric} />
                ))
              )}
            </Stack>
          );
        })}
      </Stack>
    </Stack>
  );
};

const MetricRow = ({ metric }: { metric: ProtocolImpactMetric }) => {
  const theme = useTheme();
  return (
    <Stack
      gap="6px"
      sx={{
        padding: '6px 0',
        '&:not(:last-of-type)': {
          borderBottom: `1px solid ${theme.palette.divider}`
        }
      }}
    >
      <Stack direction="row" alignItems="center" gap="8px">
        <Stack direction="row" alignItems="center" gap="4px" flex={1}>
          <Typography variant="body2">{metric.name}</Typography>
          {metric.description && (
            <CustomTooltip
              title={
                <Typography variant="caption">
                  {metric.description}
                  {metric.sessions !== undefined &&
                    ` Average over ${metric.sessions} ${
                      metric.sessions === 1 ? 'session' : 'sessions'
                    }.`}
                </Typography>
              }
              placement="top"
              sx={{ maxWidth: '400px' }}
            >
              <InfoOutlineIcon sx={{ fontSize: 14, opacity: 0.6 }} />
            </CustomTooltip>
          )}
        </Stack>
        <Typography variant="subtitle2">{`${Math.round(metric.value)}%`}</Typography>
      </Stack>
      <SegmentedBar
        value={metric.value}
        color={getHealthScoreColor(metric.value, theme)}
      />
    </Stack>
  );
};

export default ApplicationProtocolImpact;
