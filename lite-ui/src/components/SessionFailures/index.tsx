/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { Box, Stack, Typography, useTheme } from '@mui/material';
import { useSessionsWithCognition } from '@/api/scopeApi';
import { useTimeRangeStore } from '@/store';
import { useDebouncedValue } from '@/utils';
import { sessionFailureRows } from '@/utils/sessionFailures';

const capitalize = (text: string) =>
  text.charAt(0).toUpperCase() + text.slice(1);

// The cognitive failures the failure detection found in the session (the
// application and the session come from the route). Nothing is shown when it
// found none.
export const SessionFailures = () => {
  const theme = useTheme();
  const { applicationId = '', sessionId = '' } = useParams();
  const { startDate, endDate } = useTimeRangeStore();
  const debouncedStartDate = useDebouncedValue(startDate, 500);
  const debouncedEndDate = useDebouncedValue(endDate, 500);
  const { data } = useSessionsWithCognition(
    applicationId,
    debouncedStartDate,
    debouncedEndDate
  );

  const rows = useMemo(
    () =>
      sessionFailureRows(
        data?.find((session) => session.sessionId === sessionId)
          ?.cognitiveFailures
      ),
    [data, sessionId]
  );

  if (rows.length === 0) return null;

  return (
    <Stack gap={'8px'}>
      <Typography
        variant={'h6'}
      >{`Failures detected (${rows.length})`}</Typography>
      <Stack gap={'8px'}>
        {rows.map((row) => (
          <Box
            key={`${row.code}-${row.level}-${row.reasoning}`}
            sx={{
              padding: '10px 14px',
              borderRadius: 1.5,
              border: `1px solid ${theme.palette.divider}`,
              borderLeft: `3px solid ${
                row.level === 'risk'
                  ? theme.palette.warning.main
                  : theme.palette.error.main
              }`,
              backgroundColor: theme.palette.background.paper
            }}
          >
            <Stack direction={'row'} alignItems={'baseline'} gap={'8px'}>
              <Typography variant={'subtitle2'}>{row.code}</Typography>
              <Typography variant={'body2'} flex={1}>
                {row.title}
              </Typography>
              <Typography variant={'caption'} color={'text.secondary'}>
                {`${capitalize(row.level)} · ${capitalize(row.confidence)} confidence`}
              </Typography>
            </Stack>
            {row.reasoning && (
              <Typography
                variant={'body2'}
                color={'text.secondary'}
                sx={{ marginTop: '4px', whiteSpace: 'pre-wrap' }}
              >
                {row.reasoning}
              </Typography>
            )}
          </Box>
        ))}
      </Stack>
    </Stack>
  );
};
