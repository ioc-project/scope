# Dynamic Graph Growth Feature

## Overview

The **Dynamic Graph Growth** feature allows the graph to automatically grow by adding new nodes and edges at regular intervals. This is useful for:
- Testing how layout algorithms handle graphs that grow over time
- Demonstrating real-time graph evolution
- Stress-testing visualization performance with progressive complexity
- Understanding graph behavior as it scales

## How It Works

### UI Controls

Located in the **Dynamic Growth** control panel:

1. **Growth Interval Slider** (1-10 seconds, default: 3 seconds)
   - Set the time interval between node additions
   - Adjustable in real-time (changes apply to next countdown cycle)

2. **Grow Dynamically Toggle**
   - **Off:** Graph displays the selected topology normally
   - **On:** Graph starts at the selected topology and grows by adding nodes every N seconds

3. **Countdown Display**
   - Shows remaining seconds until the next node is added
   - Format: "Growth Interval: Xs"
   - Counts down: 3, 2, 1, then adds a node and resets

### Node Addition Process

When the countdown reaches 0:

1. **New Agent Node** is created: `Agent D{counter}`
   - Marked as agent type
   - Connected to previous agents via handoff edge (agent-to-agent)

2. **New Tool Node** is created: `Tool D{counter}`
   - Marked as tool type
   - Connected to new agent via tool edge (agent-to-tool)

3. **Countdown Resets** to the configured interval

4. **Layout Recalculates** automatically to accommodate new nodes

### Example Growth Sequence

**Starting topology:** complex1 (12 nodes)

```
Time 0s:    12 nodes (starting graph)
Time 3s:    14 nodes (Agent D0 + Tool D0 added)
Time 6s:    16 nodes (Agent D1 + Tool D1 added)
Time 9s:    18 nodes (Agent D2 + Tool D2 added)
...continues until growth is disabled
```

## Features

✓ **Real-time Growth:** Nodes added smoothly without layout jitter
✓ **Automatic Layout:** G6 handles edge routing and node placement
✓ **Configurable Interval:** 1-10 seconds (or more with custom slider range)
✓ **Proper Typing:** New nodes have correct agent/tool classifications
✓ **Proper Edges:** New connections respect agent→tool and agent→agent patterns
✓ **Countdown Display:** Visual feedback of when next node will be added
✓ **Resets on Toggle:** Turning off growth clears all dynamic nodes
✓ **Topology Compatible:** Works with all 8 topologies (simple, complex1-5, circular)
✓ **Layout Compatible:** Works with all 4 layout algorithms (dagre, d3-force, grid, circular)
✓ **Performance Testable:** See how layout algorithms handle progressive growth

## Implementation Details

### State Management

```typescript
// Dynamic growth state
const [growDynamically, setGrowDynamically] = useState(false);
const [countdownSeconds, setCountdownSeconds] = useState(3);
const [currentCountdown, setCurrentCountdown] = useState(countdownSeconds);
const [dynamicGraphData, setDynamicGraphData] = useState<GenericGraphData | null>(null);
const [nodeCounter, setNodeCounter] = useState(0);
const countdownIntervalRef = useRef<NodeJS.Timeout | null>(null);
```

### Core Effects

1. **Growth Interval Effect** (`useEffect` on `[growDynamically, countdownSeconds]`)
   - Manages the countdown timer
   - Adds nodes when countdown reaches 0
   - Resets countdown and increments counter
   - Cleans up interval on disable

2. **Initialization Effect** (`useEffect` on `[growDynamically]`)
   - Initializes `dynamicGraphData` from selected topology
   - Runs when growth is first enabled
   - Creates a deep copy to avoid mutating original topology

### Node/Edge Generation

**New Agent Node:**
- ID: `dynamic-node-{counter}`
- Label: `Agent D{counter}`
- Type: `agent`

**New Tool Node:**
- ID: `dynamic-tool-{counter}`
- Label: `Tool D{counter}`
- Type: `tool`

**Edges:**
- Agent-to-Agent: Connects last static agent to new agent (handoff)
- Agent-to-Tool: Connects new agent to new tool (tool call)
- Edge types properly marked for styling

### Graph Data Update

```typescript
// Uses immutable state update pattern
setDynamicGraphData((prevData) => ({
  nodes: [...prevData.nodes, newAgentNode, newToolNode],
  edges: [...prevData.edges, ...newEdges]
}));
```

## Usage Scenarios

### Scenario 1: Performance Testing
1. Select **complex5** topology (largest)
2. Set interval to **1 second** (fast growth)
3. Enable **Grow Dynamically**
4. Try different **layout algorithms**
5. Observe rendering performance as nodes accumulate

### Scenario 2: Visualization Quality
1. Select **complex1** topology (smallest)
2. Set interval to **5 seconds** (slower growth)
3. Enable **Grow Dynamically**
4. Use **Dagre** layout (best for hierarchies)
5. Watch how edge routing adjusts with each addition

### Scenario 3: Algorithm Comparison
1. Enable **Grow Dynamically** with 3-second interval
2. Try each layout algorithm:
   - **Dagre:** Hierarchical, predictable growth
   - **D3-Force:** Physics-based clustering
   - **Grid:** Regular geometric placement
   - **Circular:** Radial arrangement challenges

### Scenario 4: Stress Test
1. Select any topology
2. Set interval to **1 second**
3. Enable **Grow Dynamically** and let it run
4. Watch performance degrade as graph reaches 50+ nodes
5. Note at which scale rendering becomes slow

## Technical Considerations

### Memory Usage
- Each node addition creates 2 new nodes + 2-3 edges
- At 1-second interval: ~120 new nodes per minute
- Graph becomes slow around 100-150 total nodes (depends on layout)

### Layout Performance
- **Dagre:** Handles 100+ nodes well
- **D3-Force:** Gets slower with many nodes (physics calculations)
- **Grid:** Very fast even at 200+ nodes
- **Circular:** Fast, but aesthetics degrade with too many nodes

### Stopping Growth
- Growth continues indefinitely until **Grow Dynamically** is toggled off
- Turning off clears all dynamic nodes and resets to base topology
- Changing topology while growth is enabled will reset

### Best Practices
1. **Use Dagre** for most reliable observation
2. **Start with 3-5 second intervals** for good observation speed
3. **Stop growth manually** before reaching 100+ nodes
4. **Don't switch topologies** while growth is active (reset applies)
5. **Use zoom controls** to maintain viewable area

## Potential Enhancements

Future improvements could include:
- **Growth patterns:** Linear, exponential, random
- **Node types:** Mix of different agent/tool types
- **Edge patterns:** Different connection strategies
- **Growth limits:** Auto-stop after N nodes
- **Statistics panel:** Show current node/edge counts, growth rate
- **Performance metrics:** Render time, layout computation time
- **Pause feature:** Pause without resetting graph
- **Rewind feature:** Undo recent additions
- **Growth presets:** Pre-configured growth patterns

## Related Features

- **Zoom Control:** Use to maintain viewable area during growth
- **Layout Selection:** Compare how algorithms handle growing graphs
- **Topology Selection:** Different starting points for growth experiments
- **Show Labels:** Toggle to reduce visual complexity
- **Show Tooltips:** Understand node details as they're added

## Troubleshooting

| Issue | Solution |
|-------|----------|
| Growth not starting | Ensure toggle is ON and interval is set |
| Countdown not visible | Check if control panel is scrollable |
| Graph too crowded | Increase interval time, decrease zoom, or stop growth |
| Performance degradation | Use grid layout, reduce interval, or stop growth |
| Nodes overlap | Increase ranksep for dagre, or use d3-force |
| Edge routing poor | Switch to d3-force or grid layout |
