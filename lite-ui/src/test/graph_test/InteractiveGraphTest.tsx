/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 *
 * Interactive test page for exploring different graph visualization options.
 * Allows swapping between different layout algorithms and graph structures.
 */

import { useState, useEffect, useRef } from 'react';
import {
  Box,
  Stack,
  Button,
  Typography,
  Card,
  CardContent,
  useTheme,
  FormControlLabel,
  Switch,
  Slider
} from '@mui/material';
import { GenericGraph } from '@/components/GenericGraph/GenericGraph';
import { GenericGraphData } from '@/components/GenericGraph/types';
import { transformDataToG6Graph } from '@/utils/graphUtils';
import { TagBackgroundColorVariants } from '@open-ui-kit/core';

const NODE_MAX_WIDTH = 200;
const NODE_LABEL_HORIZONTAL_PADDING = 16;

// Simple 2-agent topology
const SIMPLE_TOPOLOGY: GenericGraphData = {
  nodes: [
    {
      id: 'agent-1',
      label: 'Agent 1',
      type: 'agent',
      data: { nodeType: 'agent', description: 'First agent' }
    },
    {
      id: 'agent-2',
      label: 'Agent 2',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Second agent' }
    },
    {
      id: 'tool-1',
      label: 'Tool 1',
      type: 'tool',
      data: { nodeType: 'tool', description: 'First tool' }
    }
  ],
  edges: [
    {
      id: 'e1',
      source: 'agent-1',
      target: 'agent-2',
      data: { isToolEdge: false, conditional: false, label: null }
    },
    {
      id: 'e2',
      source: 'agent-1',
      target: 'tool-1',
      data: { isToolEdge: true, conditional: false, label: null }
    }
  ]
};

// Complex topology with branching
const COMPLEX_TOPOLOGY: GenericGraphData = {
  nodes: [
    {
      id: 'router',
      label: 'Router',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Main router' }
    },
    {
      id: 'agent-a',
      label: 'Agent A',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Processing path A' }
    },
    {
      id: 'agent-b',
      label: 'Agent B',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Processing path B' }
    },
    {
      id: 'agent-c',
      label: 'Agent C',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Processing path C' }
    },
    {
      id: 'finalizer',
      label: 'Finalizer',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Final aggregator' }
    },
    {
      id: 'tool-search',
      label: 'Search',
      type: 'tool',
      data: { nodeType: 'tool', description: 'Search tool' }
    },
    {
      id: 'tool-db',
      label: 'Database',
      type: 'tool',
      data: { nodeType: 'tool', description: 'Database' }
    },
    {
      id: 'tool-api',
      label: 'API',
      type: 'tool',
      data: { nodeType: 'tool', description: 'External API' }
    },
    {
      id: 'tool-format',
      label: 'Formatter',
      type: 'tool',
      data: { nodeType: 'tool', description: 'Output formatter' }
    }
  ],
  edges: [
    // Router edges
    {
      id: 'e-router-a',
      source: 'router',
      target: 'agent-a',
      data: { isToolEdge: false, conditional: true, label: 'Path A' }
    },
    {
      id: 'e-router-b',
      source: 'router',
      target: 'agent-b',
      data: { isToolEdge: false, conditional: true, label: 'Path B' }
    },
    {
      id: 'e-router-c',
      source: 'router',
      target: 'agent-c',
      data: { isToolEdge: false, conditional: true, label: 'Path C' }
    },
    // Agent to finalizer
    {
      id: 'e-a-final',
      source: 'agent-a',
      target: 'finalizer',
      data: { isToolEdge: false, conditional: false, label: null }
    },
    {
      id: 'e-b-final',
      source: 'agent-b',
      target: 'finalizer',
      data: { isToolEdge: false, conditional: false, label: null }
    },
    {
      id: 'e-c-final',
      source: 'agent-c',
      target: 'finalizer',
      data: { isToolEdge: false, conditional: false, label: null }
    },
    // Tool edges
    {
      id: 'e-a-search',
      source: 'agent-a',
      target: 'tool-search',
      data: { isToolEdge: true, conditional: false, label: null }
    },
    {
      id: 'e-b-db',
      source: 'agent-b',
      target: 'tool-db',
      data: { isToolEdge: true, conditional: false, label: null }
    },
    {
      id: 'e-c-api',
      source: 'agent-c',
      target: 'tool-api',
      data: { isToolEdge: true, conditional: false, label: null }
    },
    {
      id: 'e-final-format',
      source: 'finalizer',
      target: 'tool-format',
      data: { isToolEdge: true, conditional: false, label: null }
    }
  ]
};

// Circular/interconnected topology (harder to layout)
const CIRCULAR_TOPOLOGY: GenericGraphData = {
  nodes: [
    {
      id: 'agent-1',
      label: 'Coordinator',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Coordinator' }
    },
    {
      id: 'agent-2',
      label: 'Worker 1',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Worker 1' }
    },
    {
      id: 'agent-3',
      label: 'Worker 2',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Worker 2' }
    },
    {
      id: 'agent-4',
      label: 'Worker 3',
      type: 'agent',
      data: { nodeType: 'agent', description: 'Worker 3' }
    },
    {
      id: 'tool-shared',
      label: 'Shared Resource',
      type: 'tool',
      data: { nodeType: 'tool', description: 'Shared' }
    }
  ],
  edges: [
    // Coordinator to workers
    {
      id: 'e-coord-1',
      source: 'agent-1',
      target: 'agent-2',
      data: { isToolEdge: false, conditional: false, label: null }
    },
    {
      id: 'e-coord-2',
      source: 'agent-1',
      target: 'agent-3',
      data: { isToolEdge: false, conditional: false, label: null }
    },
    {
      id: 'e-coord-3',
      source: 'agent-1',
      target: 'agent-4',
      data: { isToolEdge: false, conditional: false, label: null }
    },
    // Workers use shared resource
    {
      id: 'e-w1-shared',
      source: 'agent-2',
      target: 'tool-shared',
      data: { isToolEdge: true, conditional: false, label: null }
    },
    {
      id: 'e-w2-shared',
      source: 'agent-3',
      target: 'tool-shared',
      data: { isToolEdge: true, conditional: false, label: null }
    },
    {
      id: 'e-w3-shared',
      source: 'agent-4',
      target: 'tool-shared',
      data: { isToolEdge: true, conditional: false, label: null }
    }
  ]
};

type LayoutType = 'dagre' | 'd3-force' | 'grid' | 'circular';
type TopologyType =
  | 'simple'
  | 'complex'
  | 'circular'
  | 'complex1'
  | 'complex2'
  | 'complex3'
  | 'complex4'
  | 'complex5';

/**
 * Generate a complex topology with n rows of agents and tools
 * Each agent connects to multiple tools, and agents handoff between rows
 */
const generateComplexTopology = (rowCount: number): GenericGraphData => {
  const nodes: any[] = [];
  const edges: any[] = [];
  let nodeId = 0;
  let edgeId = 0;

  // Create a hierarchical structure with rowCount rows
  // Each row has 2 agents and 2 tools per agent
  for (let row = 0; row < rowCount; row++) {
    const agentsPerRow = 2;
    const toolsPerAgent = 2;

    // Create agents for this row
    const agentIds: string[] = [];
    for (let i = 0; i < agentsPerRow; i++) {
      const id = `agent-${row}-${i}`;
      agentIds.push(id);
      nodes.push({
        id,
        label: `Agent R${row}A${i}`,
        type: 'agent',
        data: { nodeType: 'agent', description: `Agent at row ${row}, pos ${i}` }
      });
    }

    // Create tools and edges for each agent
    for (let i = 0; i < agentsPerRow; i++) {
      const agentId = agentIds[i];
      for (let j = 0; j < toolsPerAgent; j++) {
        const toolId = `tool-${row}-${i}-${j}`;
        nodes.push({
          id: toolId,
          label: `Tool R${row}A${i}T${j}`,
          type: 'tool',
          data: {
            nodeType: 'tool',
            description: `Tool at row ${row}, agent ${i}, tool ${j}`
          }
        });

        edges.push({
          id: `edge-${edgeId++}`,
          source: agentId,
          target: toolId,
          data: { isToolEdge: true, conditional: false, label: null }
        });
      }
    }

    // Create handoff edges from this row's agents to next row (if exists)
    if (row < rowCount - 1) {
      for (let i = 0; i < agentsPerRow; i++) {
        const sourceAgent = agentIds[i];
        const targetAgent = `agent-${row + 1}-${i}`;
        edges.push({
          id: `edge-${edgeId++}`,
          source: sourceAgent,
          target: targetAgent,
          data: { isToolEdge: false, conditional: false, label: null }
        });
      }

      // Add cross-agent connections within rows for more complexity
      if (agentsPerRow > 1) {
        for (let i = 0; i < agentsPerRow - 1; i++) {
          edges.push({
            id: `edge-${edgeId++}`,
            source: agentIds[i],
            target: agentIds[i + 1],
            data: { isToolEdge: false, conditional: false, label: null }
          });
        }
      }
    }
  }

  return { nodes, edges };
};

// Pre-generated complex topologies (2x scaling factor)
const COMPLEX1_TOPOLOGY = generateComplexTopology(2); // 4 agents, 8 tools, ~12 edges
const COMPLEX2_TOPOLOGY = generateComplexTopology(3); // 6 agents, 12 tools, ~20 edges
const COMPLEX3_TOPOLOGY = generateComplexTopology(4); // 8 agents, 16 tools, ~28 edges
const COMPLEX4_TOPOLOGY = generateComplexTopology(5); // 10 agents, 20 tools, ~36 edges
const COMPLEX5_TOPOLOGY = generateComplexTopology(6); // 12 agents, 24 tools, ~44 edges

export const InteractiveGraphTest = () => {
  const theme = useTheme();
  const [layoutType, setLayoutType] = useState<LayoutType>('dagre');
  const [topologyType, setTopologyType] = useState<TopologyType>('complex');
  const [showLabels, setShowLabels] = useState(true);
  const [showTooltips, setShowTooltips] = useState(true);
  const [reloadKey, setReloadKey] = useState(0);
  const [zoom, setZoom] = useState(1);
  const graphRef = useRef<any>(null);

  // Dynamic growth state
  const [growDynamically, setGrowDynamically] = useState(false);
  const [countdownSeconds, setCountdownSeconds] = useState(3);
  const [currentCountdown, setCurrentCountdown] = useState(countdownSeconds);
  const [dynamicGraphData, setDynamicGraphData] = useState<GenericGraphData | null>(null);
  const [nodeCounter, setNodeCounter] = useState(0);
  const [globalNodeLabelCounter, setGlobalNodeLabelCounter] = useState(1);
  const countdownIntervalRef = useRef<NodeJS.Timeout | null>(null);
  const nodeCounterRef = useRef(0);
  const nodeLabelCounterRef = useRef(1);
  const isAgentTurnRef = useRef(true);

  const handleReload = () => {
    setReloadKey((prev) => prev + 1);
  };

  // Auto-reload graph when layout or topology changes
  useEffect(() => {
    handleReload();
  }, [layoutType, topologyType]);

  // Dynamic graph growth effect
  useEffect(() => {
    if (!growDynamically) {
      if (countdownIntervalRef.current) {
        clearInterval(countdownIntervalRef.current);
        countdownIntervalRef.current = null;
      }
      setCurrentCountdown(countdownSeconds);
      return;
    }

    // Initialize counters and countdown on start
    setCurrentCountdown(countdownSeconds);
    setNodeCounter(0);
    nodeCounterRef.current = 0;
    nodeLabelCounterRef.current = 1;
    isAgentTurnRef.current = true;

    countdownIntervalRef.current = setInterval(() => {
      setCurrentCountdown((prev) => {
        const next = prev - 1;
        
        // When countdown hits exactly 0, add new node
        if (next === 0) {
          // Add single node and edge to dynamic graph
          setDynamicGraphData((prevData) => {
            if (!prevData) return prevData;

            const nodeLabel = `node_${String(nodeLabelCounterRef.current).padStart(4, '0')}`;
            const newNodeId = `dynamic-node-${nodeCounterRef.current}`;
            const nodeType = isAgentTurnRef.current ? 'agent' : 'tool';

            // Create new node
            const newNode = {
              id: newNodeId,
              label: nodeLabel,
              type: nodeType,
              data: {
                nodeType: nodeType,
                description: `Dynamically added ${nodeType} ${nodeCounterRef.current}`
              }
            };

            // Create edge from last node of different type to new node
            const newEdges = [...prevData.edges];
            const lastNodeOfOtherType = prevData.nodes.find((n) =>
              isAgentTurnRef.current ? n.type === 'tool' : n.type === 'agent'
            );
            
            if (lastNodeOfOtherType) {
              newEdges.push({
                id: `edge-dyn-${nodeCounterRef.current}`,
                source: lastNodeOfOtherType.id,
                target: newNodeId,
                data: { 
                  isToolEdge: !isAgentTurnRef.current, 
                  conditional: false, 
                  label: null 
                }
              });
            }

            nodeLabelCounterRef.current++;
            nodeCounterRef.current++;
            isAgentTurnRef.current = !isAgentTurnRef.current; // Toggle for next node
            setNodeCounter(nodeCounterRef.current);
            setGlobalNodeLabelCounter(nodeLabelCounterRef.current);
            
            console.log('Added node:', newNode.id, 'total nodes now:', prevData.nodes.length + 1);
            
            return {
              nodes: [...prevData.nodes, newNode],
              edges: newEdges
            };
          });
          
          // Return 0 to show it on screen, next tick will reset
          return 0;
        }
        
        // When we're at 0, reset to countdownSeconds for next cycle
        if (next < 0) {
          return countdownSeconds;
        }
        
        return next;
      });
    }, 1000);

    return () => {
      if (countdownIntervalRef.current) {
        clearInterval(countdownIntervalRef.current);
      }
    };
  }, [growDynamically, countdownSeconds]);

  // Initialize dynamic graph data when first switching to it or when topology changes
  useEffect(() => {
    if (growDynamically && !dynamicGraphData) {
      const baseTopology = getTopology();
      setDynamicGraphData(JSON.parse(JSON.stringify(baseTopology)));
      // Reset counters when initializing
      nodeCounterRef.current = 0;
      nodeLabelCounterRef.current = 1;
      isAgentTurnRef.current = true;
    }
  }, [growDynamically, topologyType]);

  // Update graph when dynamic graph data changes (nodes added)
  useEffect(() => {
    if (growDynamically && dynamicGraphData && graphRef.current) {
      try {
        const graph = graphRef.current;
        
        console.log('Updating graph with', dynamicGraphData.nodes.length, 'nodes');
        
        // Transform data to G6 format
        const g6Data = transformDataToG6Graph(dynamicGraphData);
        
        // Update the graph data - changeData() updates without destroying the instance
        if (typeof graph.changeData === 'function') {
          graph.changeData(g6Data);
        } else if (typeof graph.setData === 'function') {
          graph.setData(g6Data);
        } else {
          console.error('No data update method found on graph');
          return;
        }
        
        // Re-layout to position new node properly
        // This recalculates positions for all nodes including the new one
        if (typeof graph.layout === 'function') {
          graph.layout();
        }
        
      } catch (error) {
        console.error('Error updating graph:', error);
      }
    }
  }, [dynamicGraphData]);

  const getTopology = (): GenericGraphData => {
    switch (topologyType) {
      case 'simple':
        return SIMPLE_TOPOLOGY;
      case 'circular':
        return CIRCULAR_TOPOLOGY;
      case 'complex1':
        return COMPLEX1_TOPOLOGY;
      case 'complex2':
        return COMPLEX2_TOPOLOGY;
      case 'complex3':
        return COMPLEX3_TOPOLOGY;
      case 'complex4':
        return COMPLEX4_TOPOLOGY;
      case 'complex5':
        return COMPLEX5_TOPOLOGY;
      default:
        return COMPLEX_TOPOLOGY;
    }
  };

  const getLayout = () => {
    switch (layoutType) {
      case 'dagre':
        return {
          type: 'dagre',
          rankdir: 'TB',
          nodesep: 60,
          ranksep: 80,
          nodeSize: 180
        };
        // Production settings (from StaticTopology):
        // { type: 'dagre', rankdir: 'TB', nodesep: 60, ranksep: 80, nodeSize: 180 }
      case 'd3-force':
        return {
          type: 'd3-force',
          nodeSize: 180,
          manyBody: { strength: -2000, distanceMax: 1000 },
          collide: { radius: 150, strength: 1, iterations: 10 },
          link: { distance: 400 }
        };
      case 'grid':
        return {
          type: 'grid',
          cols: 4,
          nodePadding: 100
        };
      case 'circular':
        return {
          type: 'circular',
          radius: 300,
          divisions: 2
        };
      default:
        return { type: 'dagre', rankdir: 'TB', nodesep: 60, ranksep: 80 };
    }
  };

  const getNodeFill = (d: any) => {
    const nodeType = d.data?.data?.nodeType || d.data?.type;
    if (nodeType === 'tool') {
      return (
        theme.palette.vars[TagBackgroundColorVariants.AccentDWeak] ||
        theme.palette.grey[200]
      );
    }
    return (
      theme.palette.vars?.[TagBackgroundColorVariants.AccentAWeak] ||
      theme.palette.background.paper
    );
  };

  const getNodeStroke = (d: any) => {
    const nodeType = d.data?.data?.nodeType || d.data?.type;
    if (nodeType === 'tool') {
      return (
        theme.palette.vars[TagBackgroundColorVariants.AccentDWeak] ||
        theme.palette.secondary.main
      );
    }
    return (
      theme.palette.vars?.[TagBackgroundColorVariants.AccentAWeak] ||
      theme.palette.primary.main
    );
  };

  const getEdgeLineDash = (d: any) => {
    if (d.data?.data?.isToolEdge || d.data?.isToolEdge) {
      return [4, 4];
    }
    return undefined;
  };

  const getEdgeStroke = (d: any) => {
    if (d.data?.data?.isToolEdge || d.data?.isToolEdge) {
      return (
        theme.palette.vars[TagBackgroundColorVariants.AccentDWeak] ||
        theme.palette.secondary.main
      );
    }
    return (
      theme.palette.vars?.interactivePrimaryDefaultDefault ||
      theme.palette.primary.main
    );
  };

  return (
    <Stack
      direction="column"
      gap={2}
      sx={{ width: '100%', height: '100vh', p: 2 }}
    >
      {/* Control Panel */}
      <Card>
        <CardContent>
          <Stack direction="column" gap={2}>
            <Typography variant="h6">Graph Visualization Test</Typography>

            <Stack direction="row" gap={2} sx={{ flexWrap: 'wrap' }}>
              <Stack direction="column" gap={1}>
                <Typography variant="subtitle2">Layout Algorithm</Typography>
                <Stack direction="row" gap={1}>
                  {(['dagre', 'd3-force', 'grid', 'circular'] as LayoutType[]).map(
                    (layout) => (
                      <Button
                        key={layout}
                        variant={layoutType === layout ? 'contained' : 'outlined'}
                        size="small"
                        onClick={() => setLayoutType(layout)}
                      >
                        {layout}
                      </Button>
                    )
                  )}
                </Stack>
              </Stack>

              <Stack direction="column" gap={1}>
                <Typography variant="subtitle2">Topology</Typography>
                <Stack direction="row" gap={1} sx={{ flexWrap: 'wrap' }}>
                  {(['simple', 'complex', 'circular', 'complex1', 'complex2', 'complex3', 'complex4', 'complex5'] as TopologyType[]).map(
                    (topo) => (
                      <Button
                        key={topo}
                        variant={topologyType === topo ? 'contained' : 'outlined'}
                        size="small"
                        onClick={() => setTopologyType(topo)}
                      >
                        {topo}
                      </Button>
                    )
                  )}
                </Stack>
              </Stack>
            </Stack>

            {/* Zoom Control */}
            <Stack direction="column" gap={1} sx={{ width: '100%', maxWidth: 300 }}>
              <Typography variant="subtitle2">
                Zoom: {Math.round(zoom * 100)}%
              </Typography>
              <Slider
                value={zoom}
                onChange={(_, value) => {
                  const newZoom = value as number;
                  setZoom(newZoom);
                  if (graphRef.current) {
                    graphRef.current.zoomTo(newZoom);
                  }
                }}
                min={0.5}
                max={3}
                step={0.1}
                marks={[
                  { value: 0.5, label: '50%' },
                  { value: 1, label: '100%' },
                  { value: 2, label: '200%' },
                  { value: 3, label: '300%' }
                ]}
                sx={{ width: '100%' }}
              />
            </Stack>

            {/* Dynamic Growth Control */}
            <Stack direction="column" gap={2} sx={{ p: 2, bgcolor: 'action.hover', borderRadius: 1 }}>
              <Typography variant="subtitle2">Dynamic Growth</Typography>
              <Stack direction="row" gap={2} sx={{ alignItems: 'flex-start' }}>
                <Stack direction="column" gap={1} sx={{ flex: 1 }}>
                  <Typography variant="body2">
                    Growth Interval: {countdownSeconds}s
                  </Typography>
                  <Slider
                    value={countdownSeconds}
                    onChange={(_, value) => {
                      const newValue = value as number;
                      setCountdownSeconds(newValue);
                      if (!growDynamically) {
                        setCurrentCountdown(newValue);
                      }
                    }}
                    min={1}
                    max={10}
                    step={1}
                    marks={[
                      { value: 1, label: '1s' },
                      { value: 5, label: '5s' },
                      { value: 10, label: '10s' }
                    ]}
                    sx={{ width: '100%', maxWidth: 250 }}
                  />
                </Stack>
                <Stack direction="column" gap={2} sx={{ alignItems: 'center' }}>
                  <FormControlLabel
                    control={
                      <Switch
                        checked={growDynamically}
                        onChange={(e) => {
                          setGrowDynamically(e.target.checked);
                          if (!e.target.checked) {
                            setDynamicGraphData(null);
                            setNodeCounter(0);
                          }
                        }}
                      />
                    }
                    label="Grow Dynamically"
                  />
                  {growDynamically && (
                    <Box
                      sx={{
                        p: 1.5,
                        bgcolor: 'primary.main',
                        color: 'primary.contrastText',
                        borderRadius: 1,
                        minWidth: 60,
                        textAlign: 'center',
                        fontWeight: 'bold',
                        fontSize: '1.2rem'
                      }}
                    >
                      {currentCountdown}s
                    </Box>
                  )}
                </Stack>
              </Stack>
            </Stack>

            <Stack direction="row" gap={2}>
              <FormControlLabel
                control={
                  <Switch
                    checked={showLabels}
                    onChange={(e) => setShowLabels(e.target.checked)}
                  />
                }
                label="Show Labels"
              />
              <FormControlLabel
                control={
                  <Switch
                    checked={showTooltips}
                    onChange={(e) => setShowTooltips(e.target.checked)}
                  />
                }
                label="Show Tooltips"
              />
              <Button
                variant="contained"
                color="primary"
                onClick={handleReload}
                sx={{ ml: 'auto' }}
              >
                Reload Graph
              </Button>
            </Stack>
          </Stack>
        </CardContent>
      </Card>

      {/* Graph Container */}
      <Box sx={{ flex: 1, minHeight: 0 }}>
        <GenericGraph
          key={reloadKey}
          data={(growDynamically && dynamicGraphData ? dynamicGraphData : getTopology()) as any}
          layout={getLayout() as any}
          showNodeLabelTooltip={showTooltips}
          nodeProps={{
            style: {
              size: [NODE_MAX_WIDTH, 60],
              fill: getNodeFill,
              stroke: getNodeStroke,
              labelWordWrap: true,
              labelMaxLines: 1,
              labelMaxWidth: NODE_MAX_WIDTH - NODE_LABEL_HORIZONTAL_PADDING * 2,
              labelPadding: [0, NODE_LABEL_HORIZONTAL_PADDING],
              labelText: showLabels ? (d: any) => d.data?.label || 'Unknown' : () => ''
            }
          }}
          edgeProps={{
            style: {
              stroke: getEdgeStroke,
              endArrowFill: getEdgeStroke,
              lineDash: getEdgeLineDash
            }
          }}
          waitForLayout
          onGraphReady={(graph) => {
            graphRef.current = graph;
            // Apply current zoom level to newly initialized graph
            if (zoom !== 1) {
              graph.zoomTo(zoom);
            }
          }}
        />
      </Box>
    </Stack>
  );
};

export default InteractiveGraphTest;
