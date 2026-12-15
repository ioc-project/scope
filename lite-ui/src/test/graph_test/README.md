/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

# Graph Visualization Tests

This directory contains test files and examples for experimenting with different graph visualization options in the lite-ui.

## Files

### 1. `HardcodedGraphExample.tsx`

A simple component that renders a **hardcoded multi-agent system graph** using the same approach as the production code.

**What it does:**
- Creates a realistic multi-agent system topology with 4 agents and 6 tools
- Uses the same `GenericGraph` component as production code
- Applies the same styling rules (blue for agents, teal for tools)
- Uses dagre layout (hierarchical DAG)

**Example topology:**
```
Router Agent
  ├─> Research Agent ──┬─> Web Search
  │                    └─> Database Query
  │
  ├─> Analysis Agent ──┬─> Statistics Engine
  │                    └─> ML Model
  │
  └─> Report Agent ────┬─> Report Formatter
                       └─> Export Service
```

**Usage:**
```tsx
import { HardcodedGraphExample } from './test/graph_test/HardcodedGraphExample';

// In your page or component:
<HardcodedGraphExample />
```

### 2. `InteractiveGraphTest.tsx`

An interactive **testing playground** for exploring different graph visualization options.

**Features:**
- **Switch between layout algorithms:**
  - `dagre` - Hierarchical DAG layout (default, what production uses)
  - `d3-force` - Force-directed layout
  - `grid` - Grid layout
  - `circular` - Circular layout

- **Switch between topologies:**
  - `simple` - 2 agents + 1 tool (minimal test case)
  - `complex` - 5 agents with branching (realistic scenario)
  - `circular` - Coordinator pattern (harder layout challenge)

- **Toggle features:**
  - Show/hide node labels
  - Show/hide hover tooltips

**Usage:**
```tsx
import { InteractiveGraphTest } from './test/graph_test/InteractiveGraphTest';

// In your page or component (or add to routing):
<InteractiveGraphTest />
```

## How to Use These Files

### Option 1: Add to Routes
Edit `src/routes/routes.tsx` and add a test route:
```tsx
{
  path: '/test/graph',
  element: <InteractiveGraphTest />
}
```

### Option 2: Render in an Existing Page
Import and render directly in any component:
```tsx
import { HardcodedGraphExample } from '../../test/graph_test/HardcodedGraphExample';

export const MyTestPage = () => (
  <Box sx={{ width: '100%', height: '100vh' }}>
    <HardcodedGraphExample />
  </Box>
);
```

### Option 3: Create a Dev Component
Create a simple dev component that only loads in development:
```tsx
// In src/components/DevTools/GraphTestDevTools.tsx
import { InteractiveGraphTest } from '../../../test/graph_test/InteractiveGraphTest';

export const GraphTestDevTools = () => {
  if (process.env.NODE_ENV !== 'development') return null;
  return <InteractiveGraphTest />;
};
```

## Understanding the Graph Structure

Both files use the same `GenericGraphData` interface:

```tsx
interface GenericGraphData {
  nodes: Array<{
    id: string;
    label: string;
    type: 'agent' | 'tool';
    data: {
      nodeType: 'agent' | 'tool';
      description: string;
    };
  }>;
  edges: Array<{
    id: string;
    source: string;
    target: string;
    data: {
      isToolEdge: boolean;      // true = agent→tool, false = agent→agent
      conditional: boolean;     // true = conditional handoff
      label: string | null;     // optional label
    };
  }>;
}
```

### Key Properties

**Nodes:**
- `type` and `nodeType` both should match (either 'agent' or 'tool')
- Blue styling for agents, teal for tools
- Description shown in tooltips

**Edges:**
- `isToolEdge: true` = dashed line (agent using a tool)
- `isToolEdge: false` = solid line with arrows (agent-to-agent handoff)
- `conditional: true` = marks a conditional routing decision
- `label` = optional text shown on the edge

## Testing Different Layouts

The interactive test lets you compare how different layout algorithms handle the same graph:

| Layout | Best For | Notes |
|--------|----------|-------|
| `dagre` | DAGs (directed acyclic graphs) | Used in production, hierarchical |
| `d3-force` | General graphs | Physics-based, good for exploration |
| `grid` | Static layouts | Predictable, boring |
| `circular` | Showcasing nodes | All nodes on circle perimeter |

## Modifying the Graphs

### Add More Nodes to `HardcodedGraphExample`:
```tsx
{
  id: 'validation-agent',
  label: 'Validation Agent',
  type: 'agent',
  data: { nodeType: 'agent', description: 'Validates outputs' }
}
```

### Add More Edges:
```tsx
{
  id: 'edge-report-validation',
  source: 'report-agent',
  target: 'validation-agent',
  data: { isToolEdge: false, conditional: false, label: 'Send for Review' }
}
```

## Common Use Cases

### Testing a New Layout Algorithm
1. Open `InteractiveGraphTest.tsx`
2. Add a new case in the `getLayout()` function
3. Test it via the UI without restarting

### Stress Testing with Large Graphs
1. Modify `COMPLEX_TOPOLOGY` to add 50+ nodes
2. Test rendering performance
3. Try different layouts to see which performs best

### Visual Design Experiments
1. Modify node/edge styling in `getNodeFill()`, `getEdgeStroke()`, etc.
2. Test new color schemes
3. Experiment with node sizes and spacing

### Production Bug Reproduction
1. Export real graph data from SCOPE API
2. Create a new topology constant
3. Render it here to test fixes before deploying

## Production Code Reference

These test files mirror the production implementation:
- `src/components/GenericGraph/GenericGraph.tsx` - Core visualization
- `src/components/StaticTopology/index.tsx` - Transforms raw topology to graph format
- `src/pages/ApplicationDetails/index.tsx` - Where the graph appears in production

See the main codebase comments for more context.
