/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { Banner, Skeleton } from '@open-ui-kit/core';
import { Stack, Typography } from '@mui/material';
import { CognitiveFailure } from '@/types/scope.type';
import { SessionFailureGroups } from '../SessionFailureGroups';
import { failureGroups } from '@/utils/sessionFailures';

interface SessionCognitiveFailuresProps {
  // Undefined while there is no data for the session.
  failures?: CognitiveFailure[];
  isLoading?: boolean;
  isError?: boolean;
}

// The cognitive failures detected for a session: its detections (what
// happened) and its risks (what could), each with the detector's reasoning.
export const SessionCognitiveFailures = ({
  failures,
  isLoading = false,
  isError = false
}: SessionCognitiveFailuresProps) => {
  if (isLoading) {
    return <Skeleton variant="rounded" height={48} />;
  }

  if (isError) {
    return (
      <Banner
        status="negative"
        text="Failed to load cognitive observability data."
      />
    );
  }

  if (!failures) return null;

  const groups = failureGroups(failures);
  const detections = groups.reduce((sum, group) => sum + group.detections, 0);
  const risks = groups.reduce((sum, group) => sum + group.risks, 0);

  return (
    <Stack gap={'8px'}>
      <Typography variant={'h6'}>
        {`Cognitive failures (${detections} detections, ${risks} risks)`}
      </Typography>
      <SessionFailureGroups
        failures={failures}
        emptyText="No cognitive failures detected for this session."
      />
    </Stack>
  );
};
