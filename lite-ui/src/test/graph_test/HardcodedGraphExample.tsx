/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 *
 * Test/Example file: Renders a hardcoded multi-agent system graph
 * using the same GenericGraph component and styling as the production code.
 */

import { Box, useTheme } from '@mui/material';
import { GenericGraph } from '@/components/GenericGraph/GenericGraph';
import { GenericGraphData } from '@/components/GenericGraph/types';
import { TagBackgroundColorVariants } from '@open-ui-kit/core';

/**
 * Hardcoded example graph data representing a multi-agent system topology.
 * This is what StaticTopology receives after transformation.
 */
const EXAMPLE_GRAPH_DATA: GenericGraphData = {
  nodes: [
    {
      id: 'router-agent',
      label: 'Router Agent',
      type: 'agent',
      data: {
        nodeType: 'agent',
        description: 'Routes incoming requests to appropriate agents'
      }
    },
    {
      id: 'research-agent',
      label: 'Research Agent',
      type: 'agent',
      data: {
        nodeType: 'agent',
        description: 'Conducts research and gathers information'
      }
    },
    {
      id: 'analysis-agent',
      label: 'Analysis Agent',
      type: 'agent',
      data: {
        nodeType: 'agent',
        description: 'Analyzes data and generates insights'
      }
    },
    {
      id: 'report-agent',
      label: 'Report Agent',
      type: 'agent',
      data: {
        nodeType: 'agent',
        description: 'Generates final reports and summaries'
      }
    },
    // Tool nodes
    {
      id: 'tool-research-search',
      label: 'Web Search',
      type: 'tool',
      data: {
        nodeType: 'tool',
        description: 'Search the web for information'
      }
    },
    {
      id: 'tool-research-db',
      label: 'Database Query',
      type: 'tool',
      data: {
        nodeType: 'tool',
        description: 'Query internal database'
      }
    },
    {
      id: 'tool-analysis-stats',
      label: 'Statistics Engine',
      type: 'tool',
      data: {
        nodeType: 'tool',
        description: 'Perform statistical analysis'
      }
    },
    {
      id: 'tool-analysis-ml',
      label: 'ML Model',
      type: 'tool',
      data: {
        nodeType: 'tool',
        description: 'Run machine learning models'
      }
    },
    {
      id: 'tool-report-format',
      label: 'Report Formatter',
      type: 'tool',
      data: {
        nodeType: 'tool',
        description: 'Format output as report'
      }
    },
    {
      id: 'tool-report-export',
      label: 'Export Service',
      type: 'tool',
      data: {
        nodeType: 'tool',
        description: 'Export report to various formats'
      }
    }
  ],
  edges: [
    // Agent-to-agent edges (handoffs)
    {
      id: 'edge-router-research',
      source: 'router-agent',
      target: 'research-agent',
      data: {
        isToolEdge: false,
        conditional: false,
        label: 'Route to Research'
      }
    },
    {
      id: 'edge-research-analysis',
      source: 'research-agent',
      target: 'analysis-agent',
      data: {
        isToolEdge: false,
        conditional: false,
        label: 'Pass Results'
      }
    },
    {
      id: 'edge-analysis-report',
      source: 'analysis-agent',
      target: 'report-agent',
      data: {
        isToolEdge: false,
        conditional: false,
        label: 'Send Insights'
      }
    },
    // Research agent tool edges
    {
      id: 'edge-research-search',
      source: 'research-agent',
      target: 'tool-research-search',
      data: {
        isToolEdge: true,
        conditional: false,
        label: null
      }
    },
    {
      id: 'edge-research-db',
      source: 'research-agent',
      target: 'tool-research-db',
      data: {
        isToolEdge: true,
        conditional: false,
        label: null
      }
    },
    // Analysis agent tool edges
    {
      id: 'edge-analysis-stats',
      source: 'analysis-agent',
      target: 'tool-analysis-stats',
      data: {
        isToolEdge: true,
        conditional: false,
        label: null
      }
    },
    {
      id: 'edge-analysis-ml',
      source: 'analysis-agent',
      target: 'tool-analysis-ml',
      data: {
        isToolEdge: true,
        conditional: false,
        label: null
      }
    },
    // Report agent tool edges
    {
      id: 'edge-report-format',
      source: 'report-agent',
      target: 'tool-report-format',
      data: {
        isToolEdge: true,
        conditional: false,
        label: null
      }
    },
    {
      id: 'edge-report-export',
      source: 'report-agent',
      target: 'tool-report-export',
      data: {
        isToolEdge: true,
        conditional: false,
        label: null
      }
    }
  ]
};

const NODE_MAX_WIDTH = 200;
const NODE_LABEL_HORIZONTAL_PADDING = 16;

/**
 * HardcodedGraphExample
 *
 * Renders the hardcoded graph using GenericGraph in the same way as StaticTopology.
 * This can be used to:
 * - Test different graph visualization options
 * - Experiment with layout algorithms
 * - Test styling changes
 * - Performance testing
 *
 * To use this in development:
 * 1. Import this component in a page or demo
 * 2. Render it with <HardcodedGraphExample />
 * 3. Modify EXAMPLE_GRAPH_DATA to test different topologies
 */
export const HardcodedGraphExample = () => {
  const theme = useTheme();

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
    <Box sx={{ width: '100%', height: '100%', minHeight: 500 }}>
      <GenericGraph
        data={EXAMPLE_GRAPH_DATA as any}
        layout={{
          type: 'dagre',
          rankdir: 'TB',
          nodesep: 60,
          ranksep: 80,
          nodeSize: 180
        }}
        showNodeLabelTooltip
        nodeProps={{
          style: {
            size: [NODE_MAX_WIDTH, 60],
            fill: getNodeFill,
            stroke: getNodeStroke,
            labelWordWrap: true,
            labelMaxLines: 1,
            labelMaxWidth: NODE_MAX_WIDTH - NODE_LABEL_HORIZONTAL_PADDING * 2,
            labelPadding: [0, NODE_LABEL_HORIZONTAL_PADDING]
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
      />
    </Box>
  );
};

export default HardcodedGraphExample;
