/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { Suspense } from 'react';
import { Sidebar } from '@/components/Sidebar';
import { Outlet } from 'react-router-dom';
import { Box, CircularProgress, Stack } from '@mui/material';

const LayoutWithSideNav = () => {
  return (
    <Stack direction={'column'} sx={{ height: '100%', width: '100%' }}>
      <Stack
        direction={'row'}
        sx={{ flex: 1, minHeight: 0, minWidth: 0, width: '100%' }}
      >
        <Sidebar />

        <Box sx={{ overflow: 'hidden', flex: 1, minWidth: 0, width: 'auto' }}>
          {/* The pages are loaded on demand: keep the sidebar while one loads. */}
          <Suspense
            fallback={
              <Box
                sx={{
                  display: 'flex',
                  justifyContent: 'center',
                  alignItems: 'center',
                  height: '100%'
                }}
              >
                <CircularProgress aria-label="Loading page" />
              </Box>
            }
          >
            <Outlet />
          </Suspense>
        </Box>
      </Stack>
    </Stack>
  );
};

export default LayoutWithSideNav;
