/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState } from 'react';
import { Chip, Stack, Tooltip, useTheme } from '@mui/material';
import { CallCognitiveFailure } from '@/api/kgInspectorApi';
import { getCognitiveFailureLabel } from '@/common/cognitiveFailureTaxonomy';
import { groupCallFailures } from '@/utils/callFailures';
import { SessionFailureList } from '../SessionFailureList';

export interface CallFailureBadgesProps {
  failures: CallCognitiveFailure[];
  // The ids of the failures whose explanation is open
  openIds: ReadonlySet<string>;
  // Opens or closes the explanation of these failures
  onToggle: (ids: string[]) => void;
  // How many badges to show before "+N" (all of them when clicked)
  maxBadges?: number;
}

const MAX_BADGES = 4;

// A small badge per failure and level found at a call (red for a detection,
// amber for a risk), to put on the top right of the call. Findings of the same
// failure and level are one badge with their count. Clicking it opens or closes
// their explanations, shown by `CallFailureDetails`.
export const CallFailureBadges = ({
  failures,
  openIds,
  onToggle,
  maxBadges = MAX_BADGES
}: CallFailureBadgesProps) => {
  const theme = useTheme();
  const [showAll, setShowAll] = useState(false);
  if (failures.length === 0) return null;

  const groups = groupCallFailures(failures);
  const hidden = showAll ? [] : groups.slice(maxBadges);
  const shown = showAll ? groups : groups.slice(0, maxBadges);

  return (
    <Stack direction="row" gap={0.5} flexWrap="wrap" justifyContent="flex-end">
      {shown.map((group) => {
        const color =
          group.level === 'risk'
            ? theme.palette.warning.main
            : theme.palette.error.main;
        const ids = group.failures.map((failure) => failure.id);
        const open = ids.some((id) => openIds.has(id));
        const count = group.failures.length;
        return (
          <Tooltip
            key={group.key}
            title={`${group.level === 'risk' ? 'Risk' : 'Detection'}: ${getCognitiveFailureLabel(group.name)}${count > 1 ? `, ${count} times` : ''}`}
          >
            <Chip
              size="small"
              label={count > 1 ? `${group.name} × ${count}` : group.name}
              aria-expanded={open}
              onClick={(event) => {
                // The badge sits in a header that collapses its turn
                event.stopPropagation();
                onToggle(ids);
              }}
              sx={{
                height: 20,
                fontSize: 11,
                fontWeight: 600,
                color: open ? theme.palette.getContrastText(color) : color,
                backgroundColor: open ? color : 'transparent',
                border: `1px solid ${color}`,
                '&:hover': {
                  backgroundColor: color,
                  color: theme.palette.getContrastText(color)
                }
              }}
            />
          </Tooltip>
        );
      })}
      {hidden.length > 0 && (
        <Tooltip
          title={hidden
            .map(
              (group) =>
                `${group.level === 'risk' ? 'Risk' : 'Detection'} ${group.name}${group.failures.length > 1 ? ` × ${group.failures.length}` : ''}`
            )
            .join(', ')}
        >
          <Chip
            size="small"
            variant="outlined"
            label={`+${hidden.length}`}
            onClick={(event) => {
              event.stopPropagation();
              setShowAll(true);
            }}
            sx={{ height: 20, fontSize: 11, fontWeight: 600 }}
          />
        </Tooltip>
      )}
      {showAll && groups.length > maxBadges && (
        <Chip
          size="small"
          variant="outlined"
          label="Less"
          onClick={(event) => {
            event.stopPropagation();
            setShowAll(false);
          }}
          sx={{ height: 20, fontSize: 11 }}
        />
      )}
    </Stack>
  );
};

// The explanation of the badges that are open, as in the other views.
export const CallFailureDetails = ({
  failures,
  openIds
}: Pick<CallFailureBadgesProps, 'failures' | 'openIds'>) => {
  const open = failures.filter((failure) => openIds.has(failure.id));
  if (open.length === 0) return null;
  return (
    <Stack sx={{ my: 1 }}>
      <SessionFailureList failures={open} />
    </Stack>
  );
};
