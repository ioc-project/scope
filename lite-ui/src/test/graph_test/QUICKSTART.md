/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 *
 * Quick Start: Testing Graph Visualizations
 *
 * This file documents the fastest way to start experimenting with
 * different graph visualization options in lite-ui.
 */

# Quick Start: Graph Visualization Testing

## Fastest Way to Test (5 minutes)

### 1. Add a Route to Routes File
Edit `lite-ui/src/routes/routes.tsx`:

```tsx
import { InteractiveGraphTest } from '../test/graph_test';

// Add this to your routes array:
{
  path: '/test/graph',
  element: <InteractiveGraphTest />
}
```

### 2. Start the Dev Server
```bash
cd lite-ui
yarn install  # if you haven't already
yarn dev
```

### 3. Navigate to Test Page
Open: `http://localhost:3000/test/graph`

### 4. Experiment
- Click buttons to switch layout algorithms
- Click buttons to switch graph topologies
- Toggle labels and tooltips on/off
- Try `dagre` (production default), then try `d3-force` for comparison

## What You Can Test

### Layout Algorithms (Interactive Test)
- **dagre** (default): Hierarchical layout, great for showing workflows
- **d3-force**: Physics simulation, organic looking
- **grid**: Boring but predictable
- **circular**: All nodes on a circle

### Graph Topologies (Interactive Test)
- **simple**: 2 agents + 1 tool (minimal)
- **complex**: 5 agents with branching (realistic)
- **circular**: Coordinator pattern with shared resource

### Styling & Features
- Node colors (blue for agents, teal for tools)
- Edge styles (solid for agent-to-agent, dashed for tool usage)
- Node labels and tooltips
- Edge arrows and labels

## Understanding What You're Looking At

### Production Graph (StaticTopology)
The graph you see in production shows:
- **Nodes**: Agents (blue) and Tools (teal)
- **Edges**: How agents hand off to each other and which tools they use
- **Layout**: Hierarchical (top-to-bottom)

### Test Graphs
The hardcoded examples show realistic multi-agent architectures:
1. **Simple**: Router → Research → Tools
2. **Complex**: Router → 3 parallel paths → Finalizer
3. **Circular**: Coordinator with worker pool

## Modifying the Test

### Add a New Topology
```tsx
// In InteractiveGraphTest.tsx, add:

const MY_TOPOLOGY: GenericGraphData = {
  nodes: [
    { id: 'agent-x', label: 'Agent X', type: 'agent', 
      data: { nodeType: 'agent', description: 'My agent' } },
    // ... more nodes
  ],
  edges: [
    { id: 'e-xy', source: 'agent-x', target: 'agent-y',
      data: { isToolEdge: false, conditional: false, label: null } },
    // ... more edges
  ]
};

// Then in getTopology():
case 'my-topology':
  return MY_TOPOLOGY;

// Then add button to toggle it:
{(['simple', 'complex', 'circular', 'my-topology'] as TopologyType[]).map(...)}
```

### Try a New Layout Algorithm
```tsx
// In getLayout():
case 'my-layout':
  return {
    type: 'my-layout',
    // ... configuration options specific to your layout
  };
```

## Performance Testing

### Large Graphs
Modify `COMPLEX_TOPOLOGY` to add 50+ nodes:
```tsx
// Generate 50 agents
for (let i = 0; i < 50; i++) {
  nodes.push({
    id: `agent-${i}`,
    label: `Agent ${i}`,
    type: 'agent',
    data: { nodeType: 'agent', description: `Agent ${i}` }
  });
}
```

Then test with different layouts to see which performs best.

### Memory Usage
Open Chrome DevTools (F12) → Memory tab:
1. Record heap snapshot before rendering graph
2. Render large graph
3. Record heap snapshot again
4. Compare to see memory impact

## Troubleshooting

### Graph Not Rendering
- Check browser console for errors
- Ensure GenericGraph component is imported correctly
- Verify graph data structure matches interface

### Layout Looks Wrong
- Try different `rankdir` values ('TB', 'LR', 'BT', 'RL')
- Adjust `nodesep` and `ranksep` for spacing
- Check if graph has cycles (dagre doesn't handle well)

### Performance Issues
- Reduce number of nodes
- Try simpler layout (grid instead of d3-force)
- Check if G6 library is fully loaded

## Next Steps

After testing visualizations:
1. If you found a good layout/styling, apply to production StaticTopology
2. If layout fails for some graphs, debug with the test file
3. If performance is poor, optimize rendering or data transformation
4. Document findings for team

## Files Location
- Interactive test: `lite-ui/test/graph_test/InteractiveGraphTest.tsx`
- Simple example: `lite-ui/test/graph_test/HardcodedGraphExample.tsx`
- Detailed docs: `lite-ui/test/graph_test/README.md`
- Index/exports: `lite-ui/test/graph_test/index.ts`

## Production Code Reference
When ready to apply changes to production:
- Main component: `lite-ui/src/components/GenericGraph/GenericGraph.tsx`
- Topology transformer: `lite-ui/src/components/StaticTopology/index.tsx`
- Production page: `lite-ui/src/pages/ApplicationDetails/index.tsx`
