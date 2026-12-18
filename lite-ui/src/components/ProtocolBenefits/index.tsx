/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState } from 'react';
import { useMutationState } from '@tanstack/react-query';
import {
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Link,
  Stack,
  Theme,
  Typography,
  useTheme
} from '@mui/material';
import { Button, Spinner } from '@open-ui-kit/core';
import { useProtocolBenefits, useWriteProtocolBenefits } from '@/api/scopeApi';
import { useTimeRangeStore } from '@/store';
import { CustomTooltip } from '../CustomTooltip';
import { FormattedContent } from '../FormattedContent';

export interface ProtocolBenefitsProps {
  applicationId: string;
}

// The kit's outlined button has a 2px orange border (and a focus ring): a plain neutral one here, as in the interval picker.
const quietButton = (theme: Theme) => ({
  '&.MuiButton-sizeMedium': {
    border: `1px solid ${theme.palette.divider}`,
    color: theme.palette.vars.baseTextDefault,
    outline: 'none',
    boxShadow: 'none',
    '&:hover, &:active, &:focus, &:focus-visible': {
      border: `1px solid ${theme.palette.vars.controlBorderHover}`,
      color: theme.palette.vars.baseTextDefault,
      outline: 'none',
      boxShadow: 'none'
    },
    '&.Mui-disabled': {
      border: `1px solid ${theme.palette.divider}`
    }
  }
});

const plural = (count: number, word: string) =>
  `${count} ${word}${count === 1 ? '' : 's'}`;

// The state of the request that has Claude write the explanation, shared by the button and the summary.
const useWriting = (applicationId: string) => {
  const states = useMutationState({
    filters: { mutationKey: ['writeProtocolBenefits', applicationId] },
    select: (mutation) => ({
      status: mutation.state.status,
      error: mutation.state.error as Error | null
    })
  });
  const last = states[states.length - 1];
  return {
    pending: last?.status === 'pending',
    error: last?.status === 'error' ? (last.error?.message ?? 'Failed') : null
  };
};

// The button that has Claude explain what ACCORD and CONCORD brought to the sessions of the application, or write it
// again. It is greyed out, with the reason on hover, unless the user turned the explanation on.
export const ProtocolBenefits = ({ applicationId }: ProtocolBenefitsProps) => {
  const theme = useTheme();
  const { startDate, endDate } = useTimeRangeStore();
  const { data } = useProtocolBenefits(applicationId, startDate, endDate);
  const write = useWriteProtocolBenefits(applicationId, startDate, endDate);

  const enabled = data?.enabled === true;
  const explained = Boolean(data?.explanation);
  const newSessions = data?.newSessions ?? 0;

  const label = write.isPending
    ? 'Explaining…'
    : explained
      ? newSessions > 0
        ? `Explain again · ${plural(newSessions, 'new session')}`
        : 'Explain again'
      : 'Explain the benefits';

  return (
    <CustomTooltip
      title={
        !enabled
          ? (data?.reason ?? 'Checking whether Claude is enabled…')
          : explained
            ? 'Ask your Claude to write the explanation again, with the sessions as they are now. What the agents said in them is sent to it.'
            : 'Ask your Claude to explain what ACCORD and CONCORD brought to these sessions. What the agents said in them is sent to it.'
      }
      placement="left"
      sx={{ maxWidth: '400px' }}
    >
      {/* A disabled button gets no hover events: the span carries the tooltip. */}
      <span>
        <Button
          variant="outlined"
          sx={quietButton(theme)}
          disabled={!enabled || write.isPending}
          onClick={() => write.mutate()}
        >
          {label}
        </Button>
      </span>
    </CustomTooltip>
  );
};

// The full text of an explanation, in a dialog.
const BenefitsDialog = ({
  open,
  onClose,
  title,
  text,
  note
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  text: string;
  note: string;
}) => {
  const theme = useTheme();
  return (
    <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>{title}</DialogTitle>
      <DialogContent>
        <Stack gap="12px">
          <FormattedContent value={text} />
          <Typography
            variant="caption"
            sx={{ color: theme.palette.vars.baseTextMedium }}
          >
            {note}
          </Typography>
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button variant="outlined" sx={quietButton(theme)} onClick={onClose}>
          Close
        </Button>
      </DialogActions>
    </Dialog>
  );
};

const noteOf = (explanation: {
  generatedAt: string;
  model?: string | null;
  sessions: number;
  turns?: number | null;
}) =>
  `Written ${new Date(explanation.generatedAt).toLocaleString()} by ${
    explanation.model ?? 'Claude'
  } from ${plural(explanation.sessions, 'session')}${
    explanation.turns ? `, in ${explanation.turns} turns` : ''
  }. It comes from what the agents said in the sessions: check it against them.`;

const ShowMore = ({ onClick }: { onClick: () => void }) => (
  <Link
    component="button"
    variant="body2"
    underline="hover"
    onClick={onClick}
    sx={{ verticalAlign: 'baseline' }}
  >
    Show more
  </Link>
);

// What one protocol brought, in a few short sentences, to show above its metrics, with "Show more" for its analysis.
// Nothing is shown until an explanation was written.
export const ProtocolBenefitText = ({
  applicationId,
  protocol
}: ProtocolBenefitsProps & { protocol: string }) => {
  const { startDate, endDate } = useTimeRangeStore();
  const { data } = useProtocolBenefits(applicationId, startDate, endDate);
  const [open, setOpen] = useState(false);

  const explanation = data?.enabled ? data.explanation : null;
  const part = explanation?.protocols?.[protocol];
  if (!explanation || !part) return null;

  return (
    <>
      <Typography variant="body2" sx={{ padding: '4px 0 8px' }}>
        {part.summary}{' '}
        {part.analysis && part.analysis !== part.summary && (
          <ShowMore onClick={() => setOpen(true)} />
        )}
      </Typography>
      <BenefitsDialog
        open={open}
        onClose={() => setOpen(false)}
        title={`What ${protocol} brought`}
        text={part.analysis}
        note={noteOf(explanation)}
      />
    </>
  );
};

// An explanation written before it was split by protocol: its single summary, to show in the protocol box.
export const LegacyBenefitText = ({ applicationId }: ProtocolBenefitsProps) => {
  const { startDate, endDate } = useTimeRangeStore();
  const { data } = useProtocolBenefits(applicationId, startDate, endDate);
  const [open, setOpen] = useState(false);

  const explanation = data?.enabled ? data.explanation : null;
  if (!explanation || Object.keys(explanation.protocols ?? {}).length > 0) {
    return null;
  }
  return (
    <>
      <Typography variant="body2">
        {explanation.summary} <ShowMore onClick={() => setOpen(true)} />
      </Typography>
      <BenefitsDialog
        open={open}
        onClose={() => setOpen(false)}
        title="What ACCORD and CONCORD brought"
        text={explanation.text}
        note={noteOf(explanation)}
      />
    </>
  );
};

// Under the protocol impact: that Claude is reading the sessions, what went wrong, how many sessions arrived since the
// explanation was written, and, for an explanation written before it was split by protocol, its single summary.
export const ProtocolBenefitsSummary = ({
  applicationId
}: ProtocolBenefitsProps) => {
  const theme = useTheme();
  const { startDate, endDate } = useTimeRangeStore();
  const { data } = useProtocolBenefits(applicationId, startDate, endDate);
  const writing = useWriting(applicationId);
  const explanation = data?.explanation ?? null;
  const newSessions = data?.newSessions ?? 0;

  if (data?.enabled !== true) return null;

  if (writing.pending) {
    return (
      <Stack direction="row" alignItems="center" gap="12px">
        <Spinner />
        <Typography
          variant="body2"
          sx={{ color: theme.palette.vars.baseTextMedium }}
        >
          Claude is reading the sessions. This can take a few minutes.
        </Typography>
      </Stack>
    );
  }

  if (!explanation && !writing.error) return null;

  return (
    <Stack gap="4px">
      {explanation && newSessions > 0 && (
        <Typography
          variant="caption"
          sx={{ color: theme.palette.vars.baseTextMedium }}
        >
          {`${plural(newSessions, 'session')} arrived after this was written: explain again to include ${
            newSessions === 1 ? 'it' : 'them'
          }.`}
        </Typography>
      )}
      {writing.error && (
        <Typography variant="caption" color="error">
          {writing.error}
        </Typography>
      )}
    </Stack>
  );
};

export default ProtocolBenefits;
