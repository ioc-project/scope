import { describe, expect, it } from 'vitest';
import { Unit } from '@/types/scope.type';
import { toTimelineData } from './timelineData';

describe('toTimelineData', () => {
  it('keeps a score as the fraction the API gave, not a rounded 0 or 1', () => {
    const [low, high] = toTimelineData([
      [1797553521.5, 0.23809523809523808],
      [1797553600, 0.62]
    ]);
    expect(low.value).toEqual({
      unit: Unit.Percentage,
      value: 0.23809523809523808
    });
    expect(high.value.value).toBe(0.62);
  });

  it('takes the timestamp in seconds and gives an ISO date', () => {
    expect(toTimelineData([[1797553521, 0.5]])[0].timestamp).toBe(
      new Date(1797553521000).toISOString()
    );
  });

  it('passes a scalar through as a scalar', () => {
    expect(toTimelineData([[1, 18]], true)[0].value).toEqual({
      unit: Unit.Scalar,
      value: 18
    });
  });
});
