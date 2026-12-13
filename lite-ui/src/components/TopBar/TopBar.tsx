/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import {
  AppBar,
  Box,
  SvgIcon,
  Toolbar,
  Typography,
  useTheme
} from '@mui/material';

const TopBar = () => {
  const theme = useTheme();

  return (
    <AppBar
      position="static"
      elevation={0}
      sx={{
        backgroundColor: theme.palette.vars.baseBackgroundStrong
      }}
    >
      <Toolbar
        variant="dense"
        sx={{
          '&.MuiToolbar-root': {
            minHeight: '32px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            padding: '8px 16px'
          }
        }}
      >
        <Box sx={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <SvgIcon
            aria-hidden="true"
            viewBox="0 0 40 28"
            sx={{ width: 40, height: 28, color: 'baseTextStrong' }}
          >
            <path
              d="M2 14C6 7 12.5 2 20 2s14 5 18 12c-4 7-10.5 12-18 12S6 21 2 14Z"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
            />
            <circle
              cx="20"
              cy="14"
              r="9"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
            />
            <path
              d="M24 10a6 6 0 1 0 0 8v-4h-4"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </SvgIcon>
          <Typography
            variant="h6"
            component="div"
            sx={{
              fontWeight: 700,
              letterSpacing: '0.3px',
              color: theme.palette.vars.baseTextStrong
            }}
          >
            SCOPE lite
          </Typography>
        </Box>
      </Toolbar>
    </AppBar>
  );
};

export default TopBar;
export { TopBar };
