/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { Box, Stack, Typography, useTheme } from '@mui/material';
import { FailureLike, sessionFailureRows } from '@/utils/sessionFailures';

export interface SessionFailureListProps {
  failures: FailureLike[];
  // Shown when there is no failure
  emptyText?: string;
}

// The detections and risks of a session, the detections first, each with the
// explanation the detector gave for it. A detection is a failure that happened,
// a risk one that could.
export const SessionFailureList = ({
  failures,
  emptyText = 'No detection or risk in this session.'
}: SessionFailureListProps) => {
  const theme = useTheme();
  const rows = sessionFailureRows(failures);

  if (rows.length === 0) {
    return (
      <Typography variant={'body2'} color={'text.secondary'}>
        {emptyText}
      </Typography>
    );
  }

  return (
    <Stack gap={'8px'}>
      {rows.map((row) => {
        const color =
          row.level === 'risk'
            ? theme.palette.warning.main
            : theme.palette.error.main;
        return (
          <Box
            // A code can be reported both as a detection and as a risk.
            key={`${row.code}-${row.level}-${row.reasoning}`}
            sx={{
              padding: '10px 14px',
              borderRadius: 1.5,
              border: `1px solid ${theme.palette.divider}`,
              borderLeft: `3px solid ${color}`,
              backgroundColor: theme.palette.background.paper
            }}
          >
            <Stack direction={'row'} alignItems={'baseline'} gap={'8px'}>
              <Typography variant={'subtitle2'}>{row.code}</Typography>
              <Typography variant={'body2'} flex={1}>
                {row.title}
              </Typography>
              <Typography variant={'caption'} color={'text.secondary'}>
                {row.level === 'risk' ? 'Risk' : 'Detection'}
              </Typography>
            </Stack>
            <Typography
              variant={'body2'}
              color={'text.secondary'}
              sx={{ marginTop: '4px', whiteSpace: 'pre-wrap' }}
            >
              {row.reasoning || 'No explanation was recorded.'}
            </Typography>
          </Box>
        );
      })}
    </Stack>
  );
};
