/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState } from 'react';
import { useParams } from 'react-router-dom';
import { Box, Collapse, Stack, Typography, useTheme } from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { Spinner } from '@open-ui-kit/core';
import { useSessionCognitionProtocols } from '@/api/scopeApi';
import { CognitionMetric, CognitionProtocol } from '@/types/scope.type';
import {
  PROTOCOL_METRIC_SECTIONS,
  formatProtocolMetricValue,
  protocolMetricLabel
} from '@/utils/protocolMetrics';
import { InfoTooltip, StatusTag } from '../CognitionProtocols/primitives';

const statusOf = (protocol: CognitionProtocol) =>
  protocol.activated
    ? { label: 'Activated', tone: 'positive' as const }
    : protocol.enabled
      ? { label: 'Enabled, not activated', tone: 'warning' as const }
      : { label: 'Not enabled', tone: 'neutral' as const };

// The metrics of a protocol, by section, a line between two metrics.
const MetricsOf = ({ metrics }: { metrics: CognitionMetric[] }) => {
  const theme = useTheme();
  return (
    <Box
      sx={{
        display: 'grid',
        gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
        gap: '16px 24px',
        alignItems: 'start'
      }}
    >
      {PROTOCOL_METRIC_SECTIONS.map(([section, title]) => {
        const rows = metrics.filter((m) => m.section === section);
        if (rows.length === 0) return null;
        return (
          <Stack key={section}>
            <Typography
              variant="captionSemibold"
              color="text.secondary"
              sx={{ paddingBottom: '4px' }}
            >
              {title.toUpperCase()}
            </Typography>
            {rows.map((metric) => (
              <Stack
                key={metric.name}
                direction="row"
                alignItems="center"
                justifyContent="space-between"
                gap="8px"
                sx={{
                  padding: '6px 0',
                  borderTop: `1px solid ${theme.palette.divider}`
                }}
              >
                <Stack direction="row" alignItems="center" gap="4px">
                  <Typography variant="body2">
                    {protocolMetricLabel(metric.name)}
                  </Typography>
                  {metric.reasoning && (
                    <InfoTooltip description={metric.reasoning} />
                  )}
                </Stack>
                <Typography variant="body2Semibold">
                  {formatProtocolMetricValue(metric.name, metric.value)}
                </Typography>
              </Stack>
            ))}
          </Stack>
        );
      })}
    </Box>
  );
};

// One protocol: its status on a header that expands to its metrics (collapsed by default).
const ProtocolCard = ({ protocol }: { protocol: CognitionProtocol }) => {
  const theme = useTheme();
  const [expanded, setExpanded] = useState(false);
  const status = statusOf(protocol);
  const agents = protocol.agentsActivated ?? [];
  const metrics = protocol.activated ? (protocol.metrics ?? []) : [];
  const expandable = protocol.activated;

  return (
    <Stack
      sx={{
        borderRadius: 1.5,
        border: `1px solid ${theme.palette.divider}`,
        backgroundColor: theme.palette.background.paper
      }}
    >
      <Stack
        direction="row"
        alignItems="center"
        gap="12px"
        role={expandable ? 'button' : undefined}
        tabIndex={expandable ? 0 : undefined}
        aria-expanded={expandable ? expanded : undefined}
        onClick={() => expandable && setExpanded((value) => !value)}
        onKeyDown={(event) => {
          if (expandable && (event.key === 'Enter' || event.key === ' ')) {
            event.preventDefault();
            setExpanded((value) => !value);
          }
        }}
        sx={{
          padding: '10px 14px',
          cursor: expandable ? 'pointer' : 'default',
          userSelect: 'none'
        }}
      >
        <ExpandMoreIcon
          sx={{
            width: 18,
            height: 18,
            visibility: expandable ? 'visible' : 'hidden',
            color: theme.palette.vars.baseTextWeak,
            transform: expanded ? 'none' : 'rotate(-90deg)',
            transition: 'transform 150ms'
          }}
        />
        <Typography variant="subtitle2">{protocol.protocol}</Typography>
        <StatusTag label={status.label} tone={status.tone} />
        {agents.length > 0 && (
          <Typography variant="caption" color="text.secondary" flex={1}>
            {`Used by ${agents.join(', ')}`}
          </Typography>
        )}
        {expandable && (
          <Typography
            variant="caption"
            color="text.secondary"
            sx={{ marginLeft: 'auto' }}
          >
            {`${metrics.length} ${metrics.length === 1 ? 'metric' : 'metrics'}`}
          </Typography>
        )}
      </Stack>
      <Collapse in={expanded} unmountOnExit>
        <Box sx={{ padding: '4px 14px 14px 44px' }}>
          {metrics.length > 0 ? (
            <MetricsOf metrics={metrics} />
          ) : (
            <Typography variant="body2" color="text.secondary">
              No metric computed for this protocol yet.
            </Typography>
          )}
        </Box>
      </Collapse>
    </Stack>
  );
};

// Which Cognition protocols were enabled / activated in the session (the session comes from the route);
// the metrics of those that ran open on demand.
export const SessionCognitionProtocols = () => {
  const { sessionId = '' } = useParams();
  const { data, isLoading } = useSessionCognitionProtocols(sessionId);
  const protocols = data?.protocols ?? [];

  return (
    <Stack gap="8px">
      <Stack direction="row" alignItems="center" gap="4px">
        <Typography variant="h6">Cognition protocols</Typography>
        <InfoTooltip description="Enabled: the protocol applies to the session. Activated: the agents actually started it." />
      </Stack>
      {isLoading ? (
        <Spinner />
      ) : protocols.length === 0 ? (
        <Typography variant="body2" color="text.secondary">
          No Cognition protocol was enabled in this session.
        </Typography>
      ) : (
        <Box
          sx={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(420px, 1fr))',
            gap: '16px',
            alignItems: 'start'
          }}
        >
          {protocols.map((protocol) => (
            <ProtocolCard key={protocol.protocol} protocol={protocol} />
          ))}
        </Box>
      )}
    </Stack>
  );
};

export default SessionCognitionProtocols;
