/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { Stack, Typography } from '@mui/material';
import { useSessionsWithCognition } from '@/api/scopeApi';
import { useTimeRangeStore } from '@/store';
import { useDebouncedValue } from '@/utils';
import { SessionFailureList } from '../SessionFailureList';

// The cognitive failures the failure detection found in the session (the
// application and the session come from the route). Nothing is shown when it
// found none.
export const SessionFailures = () => {
  const { applicationId = '', sessionId = '' } = useParams();
  const { startDate, endDate } = useTimeRangeStore();
  const debouncedStartDate = useDebouncedValue(startDate, 500);
  const debouncedEndDate = useDebouncedValue(endDate, 500);
  const { data } = useSessionsWithCognition(
    applicationId,
    debouncedStartDate,
    debouncedEndDate
  );

  const failures = useMemo(
    () =>
      data?.find((session) => session.sessionId === sessionId)
        ?.cognitiveFailures ?? [],
    [data, sessionId]
  );

  if (failures.length === 0) return null;

  return (
    <Stack gap={'8px'}>
      <Typography
        variant={'h6'}
      >{`Failures detected (${failures.length})`}</Typography>
      <SessionFailureList failures={failures} />
    </Stack>
  );
};
