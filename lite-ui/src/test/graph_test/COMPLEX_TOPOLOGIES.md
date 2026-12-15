# Complex Topologies (complex1 through complex5)

## Overview

Five new scalable topologies have been added to the graph visualization test suite. Each topology is progressively larger, with increasing numbers of agents, tools, and relationships.

## Topology Specifications

Each topology is generated using a hierarchical multi-row architecture with:
- **2 agents per row** - provides branching paths
- **2 tools per agent** - tools for each agent to call
- **Inter-row handoffs** - agents in row N pass work to agents in row N+1
- **Cross-agent connections** - agents within a row are connected for complexity

### complex1
- **Generated with:** `generateComplexTopology(2)`
- **Nodes:** 12 total
  - 4 agents (2 rows × 2 agents)
  - 8 tools (2 agents × 2 tools + 2 agents × 2 tools)
- **Edges:** 11 total
  - 4 agent-to-tool edges
  - 4 agent-to-tool edges
  - 2 row-to-row handoff edges
  - 1 cross-agent connection

### complex2
- **Generated with:** `generateComplexTopology(3)`
- **Nodes:** 18 total
  - 6 agents (3 rows × 2 agents)
  - 12 tools
- **Edges:** 18 total
  - Progressively more connections as topology expands

### complex3
- **Generated with:** `generateComplexTopology(4)`
- **Nodes:** 24 total
  - 8 agents (4 rows × 2 agents)
  - 16 tools
- **Edges:** 25 total
  - Demonstrates Dagre's hierarchical layout with more complexity

### complex4
- **Generated with:** `generateComplexTopology(5)`
- **Nodes:** 30 total
  - 10 agents (5 rows × 2 agents)
  - 20 tools
- **Edges:** 32 total
  - Testing point for performance with moderate-scale graphs

### complex5
- **Generated with:** `generateComplexTopology(6)`
- **Nodes:** 36 total
  - 12 agents (6 rows × 2 agents)
  - 24 tools
- **Edges:** 39 total
  - Largest topology for stress-testing layout algorithms

## Hierarchy Structure

```
Row 0: Agent R0A0 ──────────────→ Agent R0A1
       ├─Tool R0A0T0             ├─Tool R0A1T0
       └─Tool R0A0T1             └─Tool R0A1T1
            ↓                          ↓
Row 1: Agent R1A0 ──────────────→ Agent R1A1
       ├─Tool R1A0T0             ├─Tool R1A1T0
       └─Tool R1A0T1             └─Tool R1A1T1
            ↓                          ↓
Row 2: ...and so on
```

## Usage

Select any complex topology from the **Topology** button panel in the test interface:

```
Layout: [dagre] [d3-force] [grid] [circular]
Topology: [simple] [complex] [circular] [complex1] [complex2] [complex3] [complex4] [complex5]
```

## Use Cases

- **complex1 & complex2:** Test basic hierarchical layout with manageable complexity
- **complex3 & complex4:** Validate Dagre optimization with real-world-scale graphs
- **complex5:** Performance testing and stress-testing layout engines
- **All:** Experiment with different layout algorithms (dagre, d3-force, grid, circular) and zoom levels

## Implementation Details

The topologies are pre-generated at module load time:
- Zero runtime cost for topology switching (topologies are static constants)
- Each topology is fully deterministic and reproducible
- Labels encode row/agent/tool positions for debugging
- Edge types are properly marked (agent-to-agent vs agent-to-tool) for styling

## Testing Recommendations

1. **Dagre layout** (default): Best hierarchical structure, ideal for agent workflows
2. **D3-Force layout**: Shows physics-based clustering, may reveal over-connectivity
3. **Grid layout**: Tests node placement without hierarchy
4. **Circular layout**: Stress test for Dagre alternatives

Compare the same topology across different layout algorithms to understand their strengths and weaknesses.
