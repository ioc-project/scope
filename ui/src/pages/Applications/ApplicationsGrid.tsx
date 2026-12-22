/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { parseTimestamp } from '@/utils/dateUtils';
import {
  MenuItem,
  Select,
  Box,
  Stack,
  Typography,
  FormControl,
  useTheme
} from '@mui/material';
import { ApplicationCard } from '@/components';
import { ApplicationWithCognitiveCounts } from '@/types/scope.type';
import { useFeatureFlag } from '@/hooks/useFeatureFlag';
import {
  useApplications,
  useApplicationListSummaryMetrics,
  useApplicationsDetectionsAndRisks
} from '@/api/scopeApi';
import {
  RepositorySortOption,
  RepositorySortOptionLabel
} from '@/common/constants';
import { SearchInput, Spinner } from '@open-ui-kit/core';
import { useMemo, useState } from 'react';
import {
  computeOverallPerformance,
  computeOverallQuality,
  computeOverallReliability
} from '@/utils/metrics';

export const ApplicationsGrid = () => {
  const [sortBy, setSortBy] = useState<RepositorySortOption>(
    RepositorySortOption.mostRecent
  );
  const {
    data: applicationsData,
    error: applicationsError,
    isLoading: applicationsLoading
  } = useApplications();
  const [queryFilter, setQueryFilter] = useState('');

  const cognitiveObservabilityEnabled = useFeatureFlag(
    'cognitive_observability'
  );
  // Detections and risks fill in as they arrive: the page does not wait for them.
  const cognitiveCounts = useApplicationsDetectionsAndRisks(
    applicationsData?.applications?.map(
      (application) => application.applicationName
    ) ?? [],
    cognitiveObservabilityEnabled
  );

  const applicationListSummaryMetrics = useApplicationListSummaryMetrics(
    applicationsData?.applications?.map(
      (application) => application.applicationName
    ) ?? []
  );
  const applicationListSummaryMetricsLoading =
    applicationListSummaryMetrics.some((q) => q.isLoading);
  const applicationListSummaryMetricsError = applicationListSummaryMetrics.some(
    (q) => q.error
  );

  const healthScoreByApplication = useMemo(() => {
    const scores: Record<string, number> = {};
    for (const q of applicationListSummaryMetrics) {
      const data = q.data;
      if (!data) continue;

      const qualityScore = computeOverallQuality(data.quality);
      const reliabilityScore = computeOverallReliability(data.reliability);
      const performanceScore = computeOverallPerformance(data.performance);
      const overallScore =
        (qualityScore + reliabilityScore + performanceScore) / 3;

      scores[data.applicationName] = Math.round(overallScore);
    }
    return scores;
  }, [applicationListSummaryMetrics]);

  const theme = useTheme();

  const applications = useMemo<ApplicationWithCognitiveCounts[]>(
    () =>
      (applicationsData?.applications ?? [])
        .map((application) => {
          const counts = cognitiveCounts[application.applicationName];
          return {
            ...application,
            detections: counts?.detections ?? null,
            risks: counts?.risks ?? null
          };
        })
        .filter((application) =>
          application.applicationName
            .toLowerCase()
            .includes(queryFilter.toLowerCase())
        )
        .sort((a, b) => {
          const delta =
            (parseTimestamp(b.timestamp)?.getTime() ?? 0) -
            (parseTimestamp(a.timestamp)?.getTime() ?? 0);
          return sortBy === RepositorySortOption.mostRecent ? delta : -delta;
        }),
    [applicationsData?.applications, queryFilter, sortBy, cognitiveCounts]
  );

  if (applicationsLoading || applicationListSummaryMetricsLoading) {
    return (
      <Stack
        alignItems={'center'}
        justifyContent={'center'}
        sx={{ width: '100%', height: '100%' }}
      >
        <Spinner />
      </Stack>
    );
  }

  if (applicationsError || applicationListSummaryMetricsError) {
    return <>An error occurred!</>;
  }
  return (
    <Stack direction={'column'} gap={'16px'} sx={{ paddingTop: '24px' }}>
      <SearchInput
        placeholder="Search by application name"
        value={queryFilter}
        onChangeCallback={setQueryFilter}
        sx={{
          '& .MuiInputBase-root': {
            marginTop: 0,
            width: '100%',
            height: '36px'
          }
        }}
      />

      <Stack direction={'row'} justifyContent={'space-between'}>
        <Typography variant={'h6'}>{applications.length} results</Typography>
        <FormControl sx={{ width: '221px' }}>
          <Select
            value={sortBy}
            renderValue={() => RepositorySortOptionLabel[sortBy]}
            onChange={(e) => setSortBy(e.target.value)}
            label="Sort by"
            variant="standard"
            sx={{
              height: '36px',
              marginTop: 0,
              '&.MuiInputBase-root': {
                backgroundColor: theme.palette.vars.controlBackgroundDefault
              },
              '& .MuiSelect-select': {
                backgroundColor: theme.palette.vars.controlBackgroundDefault,
                color: theme.palette.vars.baseTextDefault
              }
            }}
          >
            <MenuItem value={RepositorySortOption.mostRecent}>
              {RepositorySortOptionLabel[RepositorySortOption.mostRecent]}
            </MenuItem>
            <MenuItem value={RepositorySortOption.oldest}>
              {RepositorySortOptionLabel[RepositorySortOption.oldest]}
            </MenuItem>
          </Select>
        </FormControl>
      </Stack>
      <Box
        sx={{
          display: 'grid',
          gap: '16px',
          gridTemplateColumns: 'repeat(auto-fill, minmax(370px, 1fr))'
        }}
      >
        {applications.map((application) => (
          <Box key={application.applicationName} sx={{ minWidth: 0 }}>
            <ApplicationCard
              application={application}
              healthScore={
                healthScoreByApplication[application.applicationName]
              }
            />
          </Box>
        ))}
      </Box>
    </Stack>
  );
};

export default ApplicationsGrid;
