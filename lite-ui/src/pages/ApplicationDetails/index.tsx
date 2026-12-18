/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { Box, Stack, Typography, useTheme } from '@mui/material';
import { useParams } from 'react-router-dom';
import {
  ApplicationOverview,
  ApplicationProtocolImpact,
  ProtocolBenefits,
  ProtocolBenefitsSummary,
  PageWithTitle,
  StaticTopology
} from '@/components';
import { ApplicationHeader } from '@/components/ApplicationHeader';
import { pageGradientBottomSx, pageGradientContentSx } from '@/common/styles';

const ApplicationDetails = () => {
  const theme = useTheme();
  const { applicationId = '' } = useParams();

  return (
    <Box sx={pageGradientBottomSx}>
      <PageWithTitle
        title={<ApplicationHeader applicationId={applicationId} />}
        showBreadcrumbs={false}
        sx={pageGradientContentSx}
      >
        <Stack
          direction={'column'}
          gap={{ xs: '24px', lg: '32px' }}
          sx={{
            width: '100%',
            maxWidth: '100%',
            minWidth: 0,
            height: { xs: 'auto', lg: '100%' },
            minHeight: { lg: 0 }
          }}
        >
          <ApplicationOverview applicationId={applicationId} />
          <Stack
            direction={'column'}
            gap={'16px'}
            sx={{ flexShrink: 0, width: '100%' }}
          >
            <Stack
              direction={'row'}
              alignItems={'flex-end'}
              justifyContent={'space-between'}
              gap={'16px'}
            >
              <Stack direction={'column'} gap={'4px'}>
                <Typography
                  variant={'captionSemibold'}
                  sx={{ color: theme.palette.vars.baseTextWeak }}
                >
                  COGNITION PROTOCOLS
                </Typography>
                <Typography variant={'h6'}>Protocol Impact</Typography>
              </Stack>
              <ProtocolBenefits applicationId={applicationId} />
            </Stack>
            <ApplicationProtocolImpact applicationId={applicationId} />
            <ProtocolBenefitsSummary applicationId={applicationId} />
          </Stack>
          <Stack
            direction={'column'}
            gap={'16px'}
            sx={{
              flex: { xs: '0 0 auto', lg: 1 },
              width: '100%',
              minHeight: { lg: 0 }
            }}
          >
            <Typography variant={'h6'}>Multi-agent system Topology</Typography>
            <Box
              sx={{
                flex: { xs: '0 0 auto', lg: 1 },
                height: { xs: 420, lg: 'auto' },
                minHeight: { xs: 420, lg: 500 },
                width: '100%',
                maxWidth: { xs: '100%', lg: '1260px' },
                alignSelf: 'center',
                overflow: 'hidden',
                borderRadius: '8px'
              }}
            >
              <StaticTopology />
            </Box>
          </Stack>
        </Stack>
      </PageWithTitle>
    </Box>
  );
};

export default ApplicationDetails;
