/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { describe, expect, it } from 'vitest';
import { getDisplayedSessionId } from './stringUtils';

describe('getDisplayedSessionId', () => {
  it('drops the harness prefix', () => {
    expect(getDisplayedSessionId('harness:session:0123abcd')).toBe('0123abcd');
  });

  it('keeps any other id as it is', () => {
    expect(getDisplayedSessionId('4b1c-uuid')).toBe('4b1c-uuid');
    expect(getDisplayedSessionId('')).toBe('');
  });
});
