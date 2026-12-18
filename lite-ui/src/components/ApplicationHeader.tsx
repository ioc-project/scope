/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { ReactNode, useState } from 'react';
import { Box, ButtonBase, IconButton, Typography } from '@mui/material';
import ExpandLessIcon from '@mui/icons-material/ExpandLess';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { Stack } from '@open-ui-kit/core';
import { useApplicationsIoC } from '@/api/scopeApi';

interface ApplicationHeaderProps {
  applicationId: string;
  action?: ReactNode;
  children?: ReactNode;
}

export const ApplicationHeader = ({
  applicationId,
  action,
  children
}: ApplicationHeaderProps) => {
  const [descriptionOpen, setDescriptionOpen] = useState(false);
  const { data: applicationList, isLoading, isError } = useApplicationsIoC();
  const application = applicationList?.applications.find(
    (item) => item.applicationName === applicationId
  );
  const applicationTitle =
    application?.displayName ||
    applicationId
      .replace(/[-_]+/g, ' ')
      .replace(/\b\w/g, (letter) => letter.toUpperCase());

  return (
    <Stack
      direction="column"
      sx={{ pb: 2, borderBottom: 1, borderColor: 'divider' }}
    >
      <Stack direction="row" alignItems="center" gap="8px">
        <ButtonBase
          aria-expanded={descriptionOpen}
          aria-controls="application-description"
          onClick={() => setDescriptionOpen((open) => !open)}
          sx={{
            borderRadius: '4px',
            textAlign: 'left',
            '&.Mui-focusVisible': { outline: '2px solid currentColor' }
          }}
        >
          <Typography variant="h5" sx={{ fontWeight: 400 }}>
            {applicationTitle}
          </Typography>
        </ButtonBase>
        {action}
        <Box sx={{ flex: 1 }} />
        <IconButton
          size="small"
          aria-label={
            descriptionOpen
              ? 'Hide application description'
              : 'Show application description'
          }
          aria-expanded={descriptionOpen}
          aria-controls="application-description"
          onClick={() => setDescriptionOpen((open) => !open)}
        >
          {descriptionOpen ? <ExpandLessIcon /> : <ExpandMoreIcon />}
        </IconButton>
      </Stack>
      <Box
        id="application-description"
        hidden={!descriptionOpen}
        sx={{ pt: 1 }}
      >
        {isLoading ? (
          <Typography variant="body2">Loading description...</Typography>
        ) : isError ? (
          <Typography variant="body2" color="error">
            Failed to load application description.
          </Typography>
        ) : !application ? (
          <Typography variant="body2" color="error">
            Application not found.
          </Typography>
        ) : (
          <Typography variant="body2">
            {application.description || 'No description available.'}
          </Typography>
        )}
      </Box>
      {children}
    </Stack>
  );
};
