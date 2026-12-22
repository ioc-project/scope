/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { Box, Drawer, IconButton, Stack, Typography } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import OpenInFullIcon from '@mui/icons-material/OpenInFull';
import { Link, useLocation } from 'react-router-dom';
import { ConversationTab } from '@/components/SessionDetails/ConversationTab';
import { SessionFailureGroups } from '@/components/SessionFailureGroups';
import { CognitiveFailureImpactedSession } from '@/types/scope.type';
import { PATHS } from '@/routes/routes';
import { formatDurationMs, getDisplayedResultsCount } from '@/utils';

interface SessionDetailsDrawerProps {
  applicationId: string;
  session: CognitiveFailureImpactedSession | null;
  onClose: () => void;
  backLabel?: string;
}

export const SessionDetailsDrawer = ({
  applicationId,
  session,
  onClose,
  backLabel = 'Cognitive Health'
}: SessionDetailsDrawerProps) => {
  const { pathname } = useLocation();
  const detailsPath = session
    ? PATHS.applicationSessionDetails
        .replace(':applicationId', encodeURIComponent(applicationId))
        .replace(':sessionId', encodeURIComponent(session.sessionId))
    : '';

  return (
    <Drawer
      anchor="right"
      open={Boolean(session)}
      onClose={onClose}
      slotProps={{
        paper: {
          role: 'dialog',
          'aria-modal': true,
          'aria-labelledby': 'session-drawer-title',
          sx: {
            width: { xs: '100%', md: '48%' },
            maxWidth: '100%',
            backgroundColor: '#050a10'
          }
        }
      }}
    >
      {session && (
        <>
          <Stack
            direction="row"
            alignItems="center"
            justifyContent="space-between"
            sx={{ px: 2, py: 1, borderBottom: 1, borderColor: 'divider' }}
          >
            <Typography variant="caption" sx={{ letterSpacing: 2 }}>
              SESSION DETAILS
            </Typography>
            <Stack direction="row" gap={0.5}>
              <IconButton
                component={Link}
                to={detailsPath}
                state={{
                  backTo: {
                    path: pathname,
                    label: backLabel
                  }
                }}
                aria-label="Open full session details"
                size="small"
              >
                <OpenInFullIcon fontSize="small" />
              </IconButton>
              <IconButton
                onClick={onClose}
                aria-label="Close session details"
                size="small"
              >
                <CloseIcon fontSize="small" />
              </IconButton>
            </Stack>
          </Stack>
          <Box sx={{ overflowY: 'auto', p: 2, flex: 1 }}>
            <Typography id="session-drawer-title" variant="h6" sx={{ mb: 1 }}>
              {session.sessionId}
            </Typography>
            <Typography variant="body2" sx={{ mb: 2 }}>
              Conversations
            </Typography>
            <Stack direction="row" gap={1} sx={{ mb: 3 }}>
              {[
                ['Cost', `$${session.cost.toFixed(3)}`],
                ['Token Usage', getDisplayedResultsCount(session.tokens)],
                ['Duration', formatDurationMs(session.duration)]
              ].map(([label, value]) => (
                <Box
                  key={label}
                  sx={{
                    flex: 1,
                    minWidth: 0,
                    border: 1,
                    borderColor: 'divider',
                    borderRadius: 1,
                    p: 1.5,
                    backgroundColor: 'background.default'
                  }}
                >
                  <Typography variant="caption" color="text.secondary">
                    {label}
                  </Typography>
                  <Typography variant="body1">{value}</Typography>
                </Box>
              ))}
            </Stack>
            <Typography
              variant="caption"
              color="text.secondary"
              sx={{ display: 'block', mb: 1 }}
            >
              {`Detections and risks (${session.failures.length})`}
            </Typography>
            <Box sx={{ mb: 3 }}>
              <SessionFailureGroups failures={session.failures} />
            </Box>
            <Typography
              variant="caption"
              color="text.secondary"
              sx={{ display: 'block', mb: 1 }}
            >
              Conversation
            </Typography>
            <ConversationTab
              key={session.sessionId}
              sessionId={session.sessionId}
            />
          </Box>
        </>
      )}
    </Drawer>
  );
};
