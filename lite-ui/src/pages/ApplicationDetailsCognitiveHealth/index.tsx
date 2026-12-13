/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useMemo, useState } from 'react';
import { Box, Button, IconButton, Typography, useTheme } from '@mui/material';
import FilterListIcon from '@mui/icons-material/FilterList';
import { Card, GaugeChart, Spinner, Stack } from '@open-ui-kit/core';
import { Link as RouterLink, useParams } from 'react-router-dom';
import {
  ApplicationDetailsCognitiveFailures,
  DateInterval,
  IntervalPicker,
  PageWithTitle
} from '@/components';
import { useCognitiveHealthDetails } from '@/api/scopeApi';
import { pageGradientBottomSx, pageGradientContentSx } from '@/common/styles';
import { PATHS } from '@/routes/routes.tsx';
import { SessionDetailsDrawer } from '@/components/SessionDetailsDrawer';
import { CognitiveFailureImpactedSession } from '@/types/scope.type';
import { useTimeRangeStore } from '@/store';
import { useDebouncedValue } from '@/utils';

// Gauge diameter in px (the open-ui-kit default is 132)
const GAUGE_SIZE = 132;
// 1 = the kit's default glow size; lower values shrink it.
const GAUGE_GLOW_SCALE = 0.4;

const ApplicationDetailsCognitiveHealth = () => {
  const { applicationId = '' } = useParams();
  const [selectedSession, setSelectedSession] =
    useState<CognitiveFailureImpactedSession | null>(null);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const theme = useTheme();
  const { startDate, endDate, setStartDate, setEndDate } = useTimeRangeStore();
  const debouncedStartDate = useDebouncedValue(startDate, 500);
  const debouncedEndDate = useDebouncedValue(endDate, 500);

  const { data, isLoading, isError, error } = useCognitiveHealthDetails(
    applicationId,
    debouncedStartDate,
    debouncedEndDate
  );

  const applicationDetailsPath = useMemo(
    () =>
      PATHS.application.replace(
        ':applicationId',
        encodeURIComponent(applicationId)
      ),
    [applicationId]
  );

  const applicationTitle = applicationId
    .replace(/[-_]+/g, ' ')
    .replace(/\b\w/g, (letter) => letter.toUpperCase());

  const renderContent = () => {
    if (isLoading) {
      return (
        <Stack
          alignItems="center"
          justifyContent="center"
          sx={{ width: '100%', height: '100%', minHeight: '100px' }}
        >
          <Spinner />
        </Stack>
      );
    }

    if (isError || !data) {
      return (
        <Stack gap="4px">
          <Typography color="error">
            Failed to load cognitive health.
          </Typography>
          <Typography variant="caption">
            {error instanceof Error ? error.message : ''}
          </Typography>
        </Stack>
      );
    }

    return (
      <Stack direction="column" gap="16px" sx={{ width: '100%' }}>
        <Stack
          direction="row"
          alignItems="center"
          justifyContent="space-between"
        >
          <Typography variant="h5" sx={{ fontWeight: 400 }}>
            Cognitive Health
          </Typography>
          <Typography
            component={RouterLink}
            to={applicationDetailsPath}
            variant="body2"
            sx={{
              color: theme.palette.vars.interactivePrimaryDefaultDefault,
              textDecoration: 'none',
              '&:hover': { textDecoration: 'underline' }
            }}
          >
            {'‹ Back'}
          </Typography>
        </Stack>

        <Card
          sx={{
            position: 'relative',
            width: '100%',
            background: '#000',
            paddingRight: '4px'
          }}
        >
          <Stack
            direction={{ xs: 'column', md: 'row' }}
            alignItems="center"
            gap="32px"
          >
            <Stack
              direction="column"
              alignItems="center"
              gap="4px"
              sx={{
                // The kit renders the ambient glow as the first child of the
                // gauge wrapper and doesn't expose its size, so shrink it here.
                // The kit's own transform (centering + downward offset) is
                // re-declared with the scale appended, so the centering isn't
                // scaled along with the glow. `!important` is needed because
                // the kit sets the transform as an inline style.
                '& .recharts-responsive-container > div > div:first-of-type': {
                  transform: `translate(-50%, calc(-50% + ${GAUGE_SIZE * (44 / 171.704)}px)) scale(${GAUGE_GLOW_SCALE}) !important`
                }
              }}
            >
              <GaugeChart
                variant="amber"
                customLabelComponent={
                  <Typography
                    variant="caption"
                    sx={{
                      px: 1,
                      borderRadius: '12px',
                      backgroundColor: 'rgba(255, 92, 99, 0.18)',
                      color: '#ff9399',
                      position: 'relative',
                      top: '16px',
                      textTransform: 'uppercase'
                    }}
                  >
                    {data.status}
                  </Typography>
                }
                data={[
                  {
                    name: 'Cognitive Health',
                    value: data.score
                  }
                ]}
                styleProps={{
                  customWidth: GAUGE_SIZE,
                  customHeight: GAUGE_SIZE
                }}
              />
              <Typography
                variant="caption"
                sx={{ color: theme.palette.vars.baseTextMedium }}
              >
                Cognitive Health
              </Typography>
            </Stack>

            <Stack direction="column" gap="8px" sx={{ flex: 1 }}>
              <Typography variant="body2Semibold">
                {`${data.detectedFailurePatterns} of ${data.totalFailurePatterns} failure patterns detected.`}
              </Typography>
              <Typography
                variant="caption"
                sx={{ color: theme.palette.vars.baseTextMedium }}
              >
                {data.description}
              </Typography>
            </Stack>
            <Button
              component={RouterLink}
              to={PATHS.applicationCognitiveFailureMap.replace(
                ':applicationId',
                encodeURIComponent(applicationId)
              )}
              variant="outlined"
              size="small"
              sx={{ textTransform: 'none', whiteSpace: 'nowrap' }}
            >
              Explore the cognitive failure map &rarr;
            </Button>
          </Stack>
        </Card>

        <ApplicationDetailsCognitiveFailures
          applicationId={applicationId}
          onSessionClick={setSelectedSession}
          startTime={debouncedStartDate}
          endTime={debouncedEndDate}
          failurePatterns={data.failurePatterns}
        />
      </Stack>
    );
  };

  return (
    <Box sx={pageGradientBottomSx}>
      <PageWithTitle
        title={
          <Stack
            direction="column"
            sx={{ pb: 2, borderBottom: 1, borderColor: 'divider' }}
          >
            <Stack direction="row" alignItems="center" gap="8px">
              <Typography variant="h5" sx={{ fontWeight: 400 }}>
                {applicationTitle}
              </Typography>
              <IconButton
                size="small"
                aria-label={filtersOpen ? 'Hide filters' : 'Show filters'}
                aria-expanded={filtersOpen}
                aria-controls="cognitive-health-filters"
                title={filtersOpen ? 'Hide filters' : 'Show filters'}
                onClick={() => setFiltersOpen((open) => !open)}
              >
                <FilterListIcon fontSize="small" />
              </IconButton>
            </Stack>
            <Box
              id="cognitive-health-filters"
              hidden={!filtersOpen}
              sx={{ pt: 2 }}
            >
              <Stack direction="column" gap="4px">
                <IntervalPicker
                  startDate={startDate}
                  endDate={endDate}
                  setStartDate={setStartDate}
                  setEndDate={setEndDate}
                />
                <DateInterval
                  startTime={debouncedStartDate}
                  endTime={debouncedEndDate}
                />
              </Stack>
            </Box>
          </Stack>
        }
        showBreadcrumbs={false}
        sx={pageGradientContentSx}
      >
        {renderContent()}
      </PageWithTitle>
      <SessionDetailsDrawer
        applicationId={applicationId}
        session={selectedSession}
        onClose={() => setSelectedSession(null)}
      />
    </Box>
  );
};

export default ApplicationDetailsCognitiveHealth;
