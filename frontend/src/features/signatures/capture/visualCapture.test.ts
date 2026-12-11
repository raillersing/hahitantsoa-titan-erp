import { describe, expect, it, vi } from 'vitest';
import { VisualCapture, type CaptureSnapshot } from './visualCapture';
import { bindVisualCapture } from './pointerCapture';
import { normalizePoint, paintVisualInk } from './visualInk';

const a = { x: 0.1, y: 0.2 };
const b = { x: 0.8, y: 0.7 };
function ready() {
  const capture = new VisualCapture();
  capture.setConsent(true);
  return capture;
}
function draw(capture: VisualCapture) {
  expect(capture.begin(1, a)).toBe(true);
  expect(capture.end(1, b)).toBe(true);
}

describe('local visual capture, not proof of signature', () => {
  it('requires explicit consent and refuses empty or incomplete drawings', () => {
    const capture = new VisualCapture();
    expect(capture.begin(1, a)).toBe(false);
    capture.setConsent(true);
    expect(capture.snapshot().hasVisual).toBe(false);
    capture.begin(1, a);
    expect(capture.snapshot().hasVisual).toBe(false);
    capture.end(1, a);
    expect(capture.snapshot().hasVisual).toBe(false);
    draw(capture);
    expect(capture.snapshot().hasVisual).toBe(true);
  });
  it('ignores a second pointer and discards canceled strokes', () => {
    const capture = ready();
    draw(capture);
    capture.begin(1, a);
    expect(capture.begin(2, b)).toBe(false);
    expect(capture.end(2, b)).toBe(false);
    capture.cancel(1);
    expect(capture.snapshot().drawing).toEqual([[a, b]]);
  });
  it('copies only x/y, detaches snapshots and clears on revocation', () => {
    const capture = ready();
    const input = { ...a, pressure: 0.5, time: 12 };
    capture.begin(1, input);
    input.x = 0.9;
    capture.end(1, b);
    const snapshot = capture.snapshot();
    expect(snapshot.drawing).toEqual([[a, b]]);
    expect(snapshot.drawing).not.toBe(capture.snapshot().drawing);
    capture.setConsent(false);
    expect(capture.snapshot()).toEqual({ status: 'consent_required', drawing: [], hasVisual: false });
  });
  it.each([{ x: NaN, y: 0 }, { x: 2, y: 0 }, { x: 0, y: Infinity }])('rejects malformed point %o', point => {
    expect(ready().begin(1, point)).toBe(false);
  });
  it('fails closed on point overflow and supports explicit reset', () => {
    const capture = new VisualCapture({ maxStrokes: 2, maxPoints: 2 });
    capture.setConsent(true);
    capture.begin(1, a);
    capture.move(1, b);
    expect(capture.end(1, { x: 0.5, y: 0.5 })).toBe(false);
    expect(capture.snapshot().status).toBe('limit_reached');
    expect(capture.snapshot().hasVisual).toBe(false);
    capture.clear();
    draw(capture);
  });
  it('fails closed on stroke overflow', () => {
    const capture = new VisualCapture({ maxStrokes: 1, maxPoints: 4 });
    capture.setConsent(true);
    draw(capture);
    expect(capture.begin(2, a)).toBe(false);
    expect(capture.snapshot().hasVisual).toBe(false);
  });
});

function fixture() {
  const canvas = document.createElement('canvas');
  let held: number | null = null;
  let state: CaptureSnapshot | undefined;
  vi.spyOn(canvas, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 100, 100));
  canvas.setPointerCapture = id => { held = id; };
  canvas.hasPointerCapture = id => held === id;
  canvas.releasePointerCapture = () => { held = null; };
  const api = bindVisualCapture(canvas, next => { state = next; });
  api.setConsent(true);
  function emit(type: string, fields: Partial<PointerEventInit> = {}) {
    canvas.dispatchEvent(new PointerEvent(type, {
      pointerId: 1, isPrimary: true, button: 0, clientX: 10, clientY: 20,
      cancelable: true, ...fields,
    }));
  }
  return { canvas, api, emit, state: () => state };
}

describe('DOM pointer adapter (synthetic events)', () => {
  it.each(['mouse', 'touch', 'pen'])('accepts a primary %s pointer', pointerType => {
    const { api, emit, state } = fixture();
    emit('pointerdown', { pointerType });
    emit('pointerup', { pointerType, clientX: 80, clientY: 70 });
    expect(state()?.hasVisual).toBe(true);
    api.dispose();
  });
  it.each(['pointercancel', 'lostpointercapture'])('cancels on %s', event => {
    const { api, emit, state } = fixture();
    emit('pointerdown');
    emit(event);
    expect(state()?.drawing).toEqual([]);
    api.dispose();
  });
  it('discards interrupted strokes and revokes on dispose', () => {
    const { api, emit, state } = fixture();
    emit('pointerdown');
    api.resize();
    expect(state()?.drawing).toEqual([]);
    emit('pointerdown');
    api.dispose();
    expect(state()?.status).toBe('consent_required');
    expect(state()?.drawing).toEqual([]);
    emit('pointerup', { clientX: 80 });
    expect(state()?.hasVisual).toBe(false);
  });
  it('refuses capture if pointer capture fails', () => {
    const { canvas, api, emit, state } = fixture();
    canvas.setPointerCapture = () => { throw new Error('unavailable'); };
    emit('pointerdown');
    expect(state()?.drawing).toEqual([]);
    api.dispose();
  });
});

describe('visual ink', () => {
  it('normalizes coordinates and rejects invalid bounds', () => {
    expect(normalizePoint(30, 40, new DOMRect(10, 20, 100, 100))).toEqual({ x: 0.2, y: 0.2 });
    expect(normalizePoint(30, 40, new DOMRect(10, 20, 0, 100))).toBeNull();
  });
  it('renders deterministic geometry without modifying the source', () => {
    const ctx = {
      save: vi.fn(), restore: vi.fn(), setTransform: vi.fn(), clearRect: vi.fn(),
      beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(),
    };
    const drawing = Object.freeze([Object.freeze([Object.freeze({ ...a }), Object.freeze({ ...b })])]);
    paintVisualInk(ctx as unknown as CanvasRenderingContext2D, drawing, 100, 200);
    expect(ctx.moveTo).toHaveBeenCalledWith(10, 40);
    expect(ctx.lineTo).toHaveBeenCalledWith(80, 140);
    expect(ctx.restore).toHaveBeenCalledOnce();
    expect(drawing).toEqual([[a, b]]);
  });
  it('rejects invalid dimensions and malformed geometry before painting', () => {
    const ctx = { save: vi.fn() };
    const canvasContext = ctx as unknown as CanvasRenderingContext2D;
    expect(() => paintVisualInk(canvasContext, [[a]], 8192, 8192)).toThrow();
    expect(() => paintVisualInk(canvasContext, [[{ x: NaN, y: 0 }]], 100, 100)).toThrow();
    expect(ctx.save).not.toHaveBeenCalled();
  });
});
