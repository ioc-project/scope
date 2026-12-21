import { describe, expect, it } from 'vitest';
import { sessionFailureRows } from './sessionFailures';

const failure = (name: string, confidence: any, level?: any) => ({
  name,
  confidence,
  reasoning: `why ${name}`,
  level
});

describe('sessionFailureRows', () => {
  it('has no rows without failures', () => {
    expect(sessionFailureRows(undefined)).toEqual([]);
    expect(sessionFailureRows(null)).toEqual([]);
    expect(sessionFailureRows([])).toEqual([]);
  });

  it('shows detections before risks, then by code', () => {
    const rows = sessionFailureRows([
      failure('IR-1', 'high', 'risk'),
      failure('IC-1', 'low'),
      failure('IR-1', 'high', 'detection'),
      failure('DC-4', 'medium', 'risk')
    ]);
    expect(rows.map((r) => [r.code, r.level])).toEqual([
      ['IC-1', 'detection'],
      ['IR-1', 'detection'],
      ['DC-4', 'risk'],
      ['IR-1', 'risk']
    ]);
  });

  it('titles a failure from the taxonomy, else by its code', () => {
    const [known, unknown] = sessionFailureRows([
      failure('IR-1', 'high'),
      failure('ZZ-9', 'low')
    ]);
    expect(known.title).toBe('Instruction Retention Failure');
    expect(unknown.title).toBe('ZZ-9');
  });
});
