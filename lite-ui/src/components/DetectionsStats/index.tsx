/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { Box, Stack, Typography, useTheme } from '@open-ui-kit/core';
import { CognitiveFailurePattern } from '@/types/scope.type';

export interface DetectionsStatsProps {
  pattern: CognitiveFailurePattern;
  borderColor: string;
  mutedText: string;
}

// Impacted sessions of the pattern, and its detections and risks (all the
// findings of the failure, in all these sessions), each with the color it has
// in the list and in the conversation: red for a detection, yellow for a risk.
export const DetectionsStats = ({
  pattern,
  borderColor,
  mutedText
}: DetectionsStatsProps) => {
  const theme = useTheme();

  const stats: { label: string; value: number; dotColor?: string }[] = [
    { label: 'Impacted sessions', value: pattern.impactedSessionCount },
    {
      label: 'Total detections',
      value: pattern.detections,
      dotColor: theme.palette.vars.negativeIconDefault
    },
    {
      label: 'Total risks',
      value: pattern.risks,
      dotColor: theme.palette.vars.warningIconDefault
    }
  ];

  return (
    <Stack
      direction="row"
      sx={{
        border: `1px solid ${borderColor}`,
        borderRadius: '8px'
      }}
    >
      {stats.map((stat, index) => (
        <Box
          key={stat.label}
          sx={{
            flex: '1 1 0',
            padding: '12px 16px',
            borderLeft: index === 0 ? 'none' : `1px solid ${borderColor}`
          }}
        >
          <Typography variant="h5">{stat.value}</Typography>
          <Stack direction="row" alignItems="center" gap="6px">
            {stat.dotColor && (
              <Box
                component="span"
                sx={{
                  width: '8px',
                  height: '8px',
                  borderRadius: '50%',
                  backgroundColor: stat.dotColor
                }}
              />
            )}
            <Typography variant="captionSemibold" sx={{ color: mutedText }}>
              {stat.label}
            </Typography>
          </Stack>
        </Box>
      ))}
    </Stack>
  );
};

export default DetectionsStats;
