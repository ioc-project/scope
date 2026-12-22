import { describe, expect, it } from 'vitest';
import { failureGroups, sessionFailureRows } from './sessionFailures';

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
    expect(known.title).toBe('Individual Representational Failure');
    expect(unknown.title).toBe('ZZ-9');
  });
});

describe('failureGroups', () => {
  it('groups the findings of a code and counts detections and risks', () => {
    const groups = failureGroups([
      {
        ...failure('CE-1', 'high', 'detection'),
        findings: [
          { confidence: 'high', reasoning: 'a', level: 'detection' },
          { confidence: 'high', reasoning: 'b', level: 'detection' },
          { confidence: 'low', reasoning: 'c', level: 'risk' }
        ]
      },
      failure('IE-1', 'low', 'risk')
    ]);
    expect(groups.map((g) => [g.code, g.detections, g.risks])).toEqual([
      ['CE-1', 2, 1],
      ['IE-1', 0, 1]
    ]);
    expect(groups[0].findings.map((f) => [f.level, f.reasoning])).toEqual([
      ['detection', 'a'],
      ['detection', 'b'],
      ['risk', 'c']
    ]);
    expect(groups[0].findings[2].confidence).toBe('low');
  });

  it('counts a failure that does not list its findings as one', () => {
    const [group] = failureGroups([failure('DC-4', 'high')]);
    expect([group.detections, group.risks, group.findings.length]).toEqual([
      1, 0, 1
    ]);
  });

  it('puts the codes with the most detections first', () => {
    const groups = failureGroups([
      failure('AA-1', 'low', 'risk'),
      failure('ZZ-1', 'high', 'detection')
    ]);
    expect(groups.map((g) => g.code)).toEqual(['ZZ-1', 'AA-1']);
  });

  it('has no group without failures', () => {
    expect(failureGroups(undefined)).toEqual([]);
  });
});
