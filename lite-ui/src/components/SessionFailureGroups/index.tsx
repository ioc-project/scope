/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState } from 'react';
import {
  Box,
  Chip,
  Collapse,
  IconButton,
  Stack,
  Typography,
  useTheme
} from '@mui/material';
import KeyboardArrowRightIcon from '@mui/icons-material/KeyboardArrowRight';
import KeyboardArrowDownIcon from '@mui/icons-material/KeyboardArrowDown';
import {
  FailureGroup,
  GroupableFailure,
  SessionFailureRow,
  failureGroups
} from '@/utils/sessionFailures';

export interface SessionFailureGroupsProps {
  failures: GroupableFailure[];
  // Shown when there is no failure
  emptyText?: string;
  // Opens the explanations of the failure groups at first
  defaultOpen?: boolean;
}

const plural = (count: number, word: string) =>
  `${count} ${word}${count === 1 ? '' : 's'}`;

const FindingRow = ({ finding }: { finding: SessionFailureRow }) => {
  const theme = useTheme();
  const color =
    finding.level === 'risk'
      ? theme.palette.warning.main
      : theme.palette.error.main;
  return (
    <Box
      sx={{
        padding: '8px 12px',
        borderRadius: 1,
        borderLeft: `3px solid ${color}`,
        backgroundColor: theme.palette.action.hover
      }}
    >
      <Stack direction={'row'} gap={'8px'}>
        <Typography variant={'caption'} sx={{ color, fontWeight: 600 }}>
          {finding.level === 'risk' ? 'Risk' : 'Detection'}
        </Typography>
        {finding.confidence && (
          <Typography variant={'caption'} color={'text.secondary'}>
            {`${finding.confidence} confidence`}
          </Typography>
        )}
      </Stack>
      <Typography
        variant={'body2'}
        color={'text.secondary'}
        sx={{ marginTop: '2px', whiteSpace: 'pre-wrap' }}
      >
        {finding.reasoning || 'No explanation was recorded.'}
      </Typography>
    </Box>
  );
};

const Group = ({
  group,
  defaultOpen
}: {
  group: FailureGroup;
  defaultOpen: boolean;
}) => {
  const theme = useTheme();
  const [open, setOpen] = useState(defaultOpen);
  const color =
    group.detections > 0
      ? theme.palette.error.main
      : theme.palette.warning.main;

  const count = (n: number, word: string, chipColor: string) =>
    n > 0 && (
      <Chip
        size="small"
        variant="outlined"
        label={plural(n, word)}
        sx={{
          height: 20,
          fontSize: 11,
          fontWeight: 600,
          color: chipColor,
          borderColor: chipColor
        }}
      />
    );

  return (
    <Box
      sx={{
        borderRadius: 1.5,
        border: `1px solid ${theme.palette.divider}`,
        borderLeft: `3px solid ${color}`,
        backgroundColor: theme.palette.background.paper
      }}
    >
      <Stack
        direction={'row'}
        alignItems={'center'}
        gap={'8px'}
        sx={{ padding: '10px 14px', cursor: 'pointer' }}
        onClick={() => setOpen(!open)}
      >
        <IconButton
          size="small"
          sx={{ p: 0 }}
          aria-expanded={open}
          aria-label={open ? 'Collapse' : 'Expand'}
        >
          {open ? (
            <KeyboardArrowDownIcon fontSize="small" />
          ) : (
            <KeyboardArrowRightIcon fontSize="small" />
          )}
        </IconButton>
        <Typography variant={'subtitle2'}>{group.code}</Typography>
        <Typography variant={'body2'} flex={1}>
          {group.title}
        </Typography>
        {count(group.detections, 'detection', theme.palette.error.main)}
        {count(group.risks, 'risk', theme.palette.warning.main)}
      </Stack>
      <Collapse in={open} unmountOnExit>
        <Stack gap={'6px'} sx={{ padding: '0 14px 12px 38px' }}>
          {group.findings.map((finding, index) => (
            <FindingRow key={index} finding={finding} />
          ))}
        </Stack>
      </Collapse>
    </Box>
  );
};

// The failures of a session, one line per code with how many detections and
// risks it has, which opens to each of them with its explanation.
export const SessionFailureGroups = ({
  failures,
  emptyText = 'No detection or risk in this session.',
  defaultOpen = false
}: SessionFailureGroupsProps) => {
  const groups = failureGroups(failures);

  if (groups.length === 0) {
    return (
      <Typography variant={'body2'} color={'text.secondary'}>
        {emptyText}
      </Typography>
    );
  }

  return (
    <Stack gap={'8px'}>
      {groups.map((group) => (
        <Group key={group.code} group={group} defaultOpen={defaultOpen} />
      ))}
    </Stack>
  );
};
