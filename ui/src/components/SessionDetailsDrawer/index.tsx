/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { Drawer, Box, IconButton, Stack } from '@mui/material';
import { Close as CloseIcon } from '@mui/icons-material';
import SessionDetails from '@/components/SessionDetails';
import { useTheme } from '@mui/material';

interface SessionDetailsDrawerProps {
  open: boolean;
  onClose: () => void;
  sessionId?: string;
  applicationId?: string;
  costDollars?: string | number;
  totalTokens?: string | number;
  duration?: string | number;
}

const SessionDetailsDrawer = ({
  open,
  onClose,
  sessionId,
  applicationId,
  costDollars = '0',
  totalTokens = '0',
  duration = '0'
}: SessionDetailsDrawerProps) => {
  const theme = useTheme();

  return (
    <Drawer
      anchor="right"
      open={open}
      onClose={onClose}
      PaperProps={{
        sx: {
          width: '50%',
          backgroundColor: theme.palette.background.default,
          borderLeft: `1px solid ${theme.palette.divider}`
        }
      }}
    >
      <Stack
        direction="column"
        sx={{
          height: '100%',
          display: 'flex'
        }}
      >
        {/* Header with close button */}
        <Box
          sx={{
            display: 'flex',
            justifyContent: 'flex-end',
            padding: '16px',
            borderBottom: `1px solid ${theme.palette.divider}`
          }}
        >
          <IconButton
            onClick={onClose}
            size="small"
            sx={{
              color: theme.palette.text.primary
            }}
          >
            <CloseIcon />
          </IconButton>
        </Box>

        {/* Session Details Content */}
        <Box
          sx={{
            flex: 1,
            overflow: 'auto',
            padding: '24px'
          }}
        >
          {sessionId && (
            <SessionDetails
              costDollars={costDollars}
              totalTokens={totalTokens}
              duration={duration}
            />
          )}
        </Box>
      </Stack>
    </Drawer>
  );
};

export default SessionDetailsDrawer;
