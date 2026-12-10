/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect } from 'react';
import { Box, Stack, Typography } from '@mui/material';
import {
  ExecutionTrace,
  SingleSessionInsightsList,
  WidgetCard
} from '@/components';
import { ExecutionTimeline } from '@/components/ExecutionTimeline';
import { useParams } from 'react-router';
import {
  formatDurationMs,
  getDisplayedResultsCount
} from '@/utils';
import { useApplicationSession } from '@/api/scopeApi';
import { useFeatureFlag } from '@/hooks/useFeatureFlag';

interface OverviewTabProps {
  costDollars?: string | number;
  totalTokens?: string | number;
  duration?: string | number;
}

// The props are kept for the callers but no longer used: they came from a list
// lookup that gave fake zeros for a session outside the list.
export const OverviewTab = (_props: OverviewTabProps) => {
  const { sessionId, applicationId } = useParams();
  const insightsEnabled = useFeatureFlag('insights');
  // The session is fetched by id, not looked up in a (time-limited) list: a
  // session outside the list used to show 0 everywhere.
  const { data: session } = useApplicationSession(
    applicationId ?? '',
    sessionId ?? ''
  );

  // "—" when the value is unknown (not computed yet / not found), never a fake 0.
  const liveCost =
    typeof session?.cost === 'number'
      ? session.cost.toFixed(3)
      : '—';
  const liveTokens =
    typeof session?.tokens === 'number'
      ? getDisplayedResultsCount(session.tokens)
      : '—';
  const liveDuration =
    typeof session?.duration === 'number'
      ? formatDurationMs(session.duration)
      : '—';

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [sessionId]);

  return (
    <Stack
      direction={'column'}
      sx={{
        height: '100%',
        paddingRight: '8px',
        minHeight: 0,
        minWidth: 0
      }}
    >
      <Stack direction={'row'} gap={'16px'} justifyContent={'space-between'}>
        <Stack
          direction={'column'}
          sx={{
            height: '100%',
            minHeight: 0,
            minWidth: 0,
            paddingTop: '16px'
          }}
        >
          <Box>
            <Stack direction={'row'} gap={'16px'}>
              <WidgetCard
                title={'Cost'}
                content={<Typography variant="h5">{liveCost === '—' ? liveCost : `${liveCost}$`}</Typography>}
              />
              <WidgetCard
                title={'Token Usage'}
                content={
                  <Typography variant="h5">{liveTokens === '—' ? liveTokens : `${liveTokens} tokens`}</Typography>
                }
              />
              <WidgetCard
                title={'Duration'}
                content={<Typography variant="h5">{liveDuration}</Typography>}
              />
            </Stack>
          </Box>

          <Box sx={{ flex: 1, minHeight: 0, minWidth: 0 }}>
            <ExecutionTrace />
          </Box>
        </Stack>

        {sessionId && insightsEnabled && (
          <SingleSessionInsightsList sessionId={sessionId} />
        )}
      </Stack>

      {sessionId && (
        <Box sx={{ minHeight: 0 }}>
          <ExecutionTimeline sessionId={sessionId} height="auto" />
        </Box>
      )}
    </Stack>
  );
};
