import { describe, expect, it, vi } from 'vitest';
import { paintVisualInk } from './visualInk';

const a = { x: 0.1, y: 0.2 };
const b = { x: 0.8, y: 0.7 };

describe('visual ink preflight validation', () => {
  it.each([0, 1, 2])('rejects a missing point at index %i before canvas mutation', index => {
    const stroke = [a, b, a];
    delete stroke[index];
    const ctx = { save: vi.fn(), clearRect: vi.fn() };
    expect(() => paintVisualInk(ctx as unknown as CanvasRenderingContext2D,
      [[a, b], stroke], 100, 200)).toThrow('invalid_drawing');
    expect(ctx.save).not.toHaveBeenCalled();
    expect(ctx.clearRect).not.toHaveBeenCalled();
  });
  it.each([0, 1, 2])('rejects a missing stroke at index %i before canvas mutation', index => {
    const drawing = [[a, b], [b, a], [a]];
    delete drawing[index];
    const ctx = { save: vi.fn(), clearRect: vi.fn() };
    expect(() => paintVisualInk(ctx as unknown as CanvasRenderingContext2D,
      drawing, 100, 200)).toThrow('invalid_drawing');
    expect(ctx.save).not.toHaveBeenCalled();
    expect(ctx.clearRect).not.toHaveBeenCalled();
  });
});
