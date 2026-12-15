/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 *
 * Example: How to integrate the graph tests into the existing routes.
 *
 * This file shows the exact changes needed to add the test pages to your
 * router configuration so you can visit them in development.
 */

// ===========================================================================
// OPTION 1: Add to src/routes/routes.tsx
// ===========================================================================
/*
Current routes.tsx imports:
  import ApplicationDetails from '@/pages/ApplicationDetails';
  import SessionDetails from '@/pages/SessionDetails';
  ... other imports ...

ADD THIS IMPORT:
  import { InteractiveGraphTest, HardcodedGraphExample } from '@/test/graph_test';

Current route array:
  export const PATHS = {
    applications: '/applications',
    application: '/applications/:applicationId',
    sessionDetails: '/applications/:applicationId/session/:sessionId'
  };
  
  export const routes: RouteObject[] = [
    ... existing routes ...
  ];

ADD THESE ROUTE PATHS:
  export const PATHS = {
    applications: '/applications',
    application: '/applications/:applicationId',
    sessionDetails: '/applications/:applicationId/session/:sessionId',
    testGraphInteractive: '/test/graph/interactive',  // <-- ADD
    testGraphExample: '/test/graph/example'            // <-- ADD
  };

ADD THESE ROUTES:
  export const routes: RouteObject[] = [
    ... existing routes ...,
    
    // Test routes (remove in production or wrap in development check)
    {
      path: PATHS.testGraphInteractive,
      element: <InteractiveGraphTest />
    },
    {
      path: PATHS.testGraphExample,
      element: <HardcodedGraphExample />
    }
  ];
*/

// ===========================================================================
// OPTION 2: Create a separate dev-only component
// ===========================================================================
/*
File: src/components/DevTools/GraphTestRouter.tsx

import { RouteObject } from 'react-router-dom';
import { InteractiveGraphTest, HardcodedGraphExample } from '@/test/graph_test';

// Only include test routes in development
export const graphTestRoutes: RouteObject[] =
  process.env.NODE_ENV === 'development'
    ? [
        {
          path: '/test/graph/interactive',
          element: <InteractiveGraphTest />
        },
        {
          path: '/test/graph/example',
          element: <HardcodedGraphExample />
        }
      ]
    : [];

Then in routes.tsx:
  import { graphTestRoutes } from '@/components/DevTools/GraphTestRouter';
  
  export const routes: RouteObject[] = [
    ... existing routes ...,
    ...graphTestRoutes
  ];
*/

// ===========================================================================
// OPTION 3: Render in a dedicated dev page
// ===========================================================================
/*
File: src/pages/DevTools/GraphTestPage.tsx

import { useState } from 'react';
import { Box, Tabs, Tab, Typography } from '@mui/material';
import { InteractiveGraphTest, HardcodedGraphExample } from '@/test/graph_test';

export const GraphTestPage = () => {
  const [tab, setTab] = useState<'interactive' | 'example'>('interactive');

  if (process.env.NODE_ENV !== 'development') {
    return <Typography>Not available in production</Typography>;
  }

  return (
    <Box sx={{ width: '100%', height: '100vh', display: 'flex', flexDirection: 'column' }}>
      <Tabs value={tab} onChange={(_, newTab) => setTab(newTab)}>
        <Tab label="Interactive Test" value="interactive" />
        <Tab label="Hardcoded Example" value="example" />
      </Tabs>
      <Box sx={{ flex: 1, minHeight: 0 }}>
        {tab === 'interactive' && <InteractiveGraphTest />}
        {tab === 'example' && <HardcodedGraphExample />}
      </Box>
    </Box>
  );
};

Then add to routes:
  {
    path: '/dev/graph-test',
    element: <GraphTestPage />,
    loader: () => {
      if (process.env.NODE_ENV !== 'development') {
        throw new Response('Not Found', { status: 404 });
      }
      return null;
    }
  }
*/

// ===========================================================================
// OPTION 4: Add Navigation Link (Optional)
// ===========================================================================
/*
In your Sidebar or Navigation component:

import { Link as RouterLink } from 'react-router-dom';

// Add this link in development only:
{process.env.NODE_ENV === 'development' && (
  <Link
    component={RouterLink}
    to="/test/graph/interactive"
    sx={{ p: 1, display: 'block', color: 'primary.main' }}
  >
    Graph Visualization Test
  </Link>
)}
*/

// ===========================================================================
// QUICK TEST: Verify the Import Works
// ===========================================================================
/*
Before adding routes, test that the imports work:

In a temporary file or console:
  import { InteractiveGraphTest, HardcodedGraphExample } from '@/test/graph_test';
  
  console.log('InteractiveGraphTest:', InteractiveGraphTest);
  console.log('HardcodedGraphExample:', HardcodedGraphExample);

Should output the React component functions without errors.
*/

// ===========================================================================
// Summary
// ===========================================================================
/*
The test files are now located in:
  /Users/pgarciav/repository/scope/scope/lite-ui/test/graph_test/

Files:
  - HardcodedGraphExample.tsx      (Simple hardcoded graph example)
  - InteractiveGraphTest.tsx       (Interactive testing playground)
  - index.ts                       (Exports for easy importing)
  - README.md                      (Detailed documentation)
  - QUICKSTART.md                  (Quick start guide)
  - routes-integration.tsx         (This file - examples)

To start using them:
  1. Choose one of the integration options above
  2. Add the import and routes to your router configuration
  3. Run `yarn dev`
  4. Navigate to the test page URL
  5. Start experimenting!

For detailed instructions, see QUICKSTART.md or README.md
*/
