/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import '@open-ui-kit/core/typography.css';
import '@xyflow/react/dist/style.css';
import { ThemeProvider, ThemeMode as KitThemeMode } from '@open-ui-kit/core';

import { BrowserRouter as Router } from 'react-router-dom';
import { Box, CssBaseline } from '@mui/material';
import { TopBar } from '@/components/TopBar/TopBar';
import { ErrorBoundary } from 'react-error-boundary';
import appRoutes from '@/routes/routes.tsx';

import { QueryClientProvider } from '@/provider';

const ErrorFallback = ({ error, reset }: { error?: Error; reset?: () => void }) => (
  <div style={{ padding: '20px', color: 'red', fontSize: '14px', fontFamily: 'monospace' }}>
    <div>Something went wrong!</div>
    {error && (
      <>
        <div style={{ marginTop: '10px', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          {error.message}
        </div>
        <div style={{ marginTop: '10px', whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontSize: '12px' }}>
          {error.stack}
        </div>
      </>
    )}
    {reset && (
      <button onClick={reset} style={{ marginTop: '10px', padding: '10px 20px', cursor: 'pointer' }}>
        Try again
      </button>
    )}
  </div>
);

const App = () => {
  return (
    <ErrorBoundary FallbackComponent={ErrorFallback}>
      <QueryClientProvider>
        <ThemeProvider defaultMode={KitThemeMode.Midnight}>
          <CssBaseline />
          <Router>
            <Box
              sx={{
                height: '100%',
                width: '100%',
                display: 'flex',
                flexDirection: 'column'
              }}
            >
              <TopBar />
              <Box sx={{ flex: 1, minHeight: 0, overflow: 'hidden' }}>
                {appRoutes}
              </Box>
            </Box>
          </Router>
        </ThemeProvider>
      </QueryClientProvider>
    </ErrorBoundary>
  );
};

export default App;
