/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import {
  GeneralSize,
  Tag,
  TagBackgroundColorVariants
} from '@open-ui-kit/core';
import { Box, Stack, Typography, Tooltip, useTheme } from '@mui/material';
import { useMemo, isValidElement } from 'react';

interface Tag {
  name: string;
  icon?: React.ReactNode;
  color?: TagBackgroundColorVariants;
}

interface TagsProps {
  tags: Tag[];
  minDisplayed?: number;
}

const Tags = ({ tags, minDisplayed = 1 }: TagsProps) => {
  const theme = useTheme();
  const displayedTags = useMemo(() => {
    return (tags ?? []).slice(0, minDisplayed);
  }, [tags, minDisplayed]);

  const overflowTags = useMemo(() => {
    return (tags ?? []).slice(minDisplayed);
  }, [tags, minDisplayed]);

  const OverflowTooltipContent = (
    <Stack direction="column" gap={'4px'}>
      {overflowTags.map((tag) => (
        <Stack direction="row" gap={'4px'} alignItems={'center'} key={tag.name}>
          <Typography variant="caption">{tag.name}</Typography>
        </Stack>
      ))}
    </Stack>
  );

  const defaultColor =
    tags?.[0]?.color ?? TagBackgroundColorVariants.AccentGWeak;

  return (
    <Stack
      gap="10px"
      flexDirection="row"
      alignItems={'center'}
      sx={{ cursor: 'pointer', minWidth: 0, maxWidth: '100%' }}
    >
      {displayedTags.map((tag) => (
        <Tooltip
          key={tag.name}
          title={tag.name}
          placement={'top'}
          slotProps={{ tooltip: { sx: { maxWidth: 500 } } }}
        >
          <Box sx={{ display: 'flex', minWidth: 0, maxWidth: '100%' }}>
            <Tag
              sx={{
                backgroundColor: theme.palette.vars.controlBackgroundMedium,
                minWidth: 0,
                maxWidth: '100%'
              }}
              size={GeneralSize.Medium}
              icon={isValidElement(tag?.icon) ? tag.icon : undefined}
            >
              {tag.name}
            </Tag>
          </Box>
        </Tooltip>
      ))}
      {overflowTags.length > 0 && (
        <Tooltip
          title={OverflowTooltipContent}
          placement={'top'}
          slotProps={{ tooltip: { sx: { maxWidth: 500 } } }}
        >
          <Box sx={{ flexShrink: 0 }}>
            <Tag
              color={defaultColor}
              size={GeneralSize.Medium}
              sx={{
                backgroundColor: theme.palette.vars.controlBackgroundMedium
              }}
            >
              +{overflowTags.length}
            </Tag>
          </Box>
        </Tooltip>
      )}
    </Stack>
  );
};

export default Tags;
