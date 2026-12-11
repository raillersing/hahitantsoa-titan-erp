/** TS-012 candidate: visual geometry only; no timestamps, pressure or device identifiers. */
export type InkPoint = Readonly<{ x: number; y: number }>;
export type InkStroke = readonly InkPoint[];
export type InkDrawing = readonly InkStroke[];
export type CaptureLimits = Readonly<{ maxStrokes: number; maxPoints: number }>;
export const DEFAULT_LIMITS: CaptureLimits = Object.freeze({ maxStrokes: 128, maxPoints: 8192 });

export function validPoint(point: InkPoint): boolean {
  return Number.isFinite(point.x) && Number.isFinite(point.y)
    && point.x >= 0 && point.x <= 1 && point.y >= 0 && point.y <= 1;
}

export function normalizePoint(x: number, y: number, bounds: Pick<DOMRect, 'left' | 'top' | 'width' | 'height'>): InkPoint | null {
  if (![x, y, bounds.left, bounds.top, bounds.width, bounds.height].every(Number.isFinite)
      || bounds.width <= 0 || bounds.height <= 0) return null;
  const nx = (x - bounds.left) / bounds.width;
  const ny = (y - bounds.top) / bounds.height;
  if (!Number.isFinite(nx) || !Number.isFinite(ny)) return null;
  return { x: Math.max(0, Math.min(1, nx)), y: Math.max(0, Math.min(1, ny)) };
}

/** Derived preview only; never mutate source geometry. No claim of biometric fidelity. */
export function paintVisualInk(ctx: CanvasRenderingContext2D, drawing: InkDrawing, width: number, height: number): void {
  if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) || width <= 0 || height <= 0
      || width > 8192 || height > 8192 || width * height > 16_777_216) throw new RangeError('invalid_canvas_size');
  if (!Array.isArray(drawing) || drawing.length > DEFAULT_LIMITS.maxStrokes) throw new RangeError('invalid_drawing');
  let points = 0;
  for (const stroke of drawing) {
    if (!Array.isArray(stroke) || !stroke.length) throw new RangeError('invalid_drawing');
    points += stroke.length;
    if (points > DEFAULT_LIMITS.maxPoints) throw new RangeError('invalid_drawing');
    // Array.every skips holes; validate every index before changing the canvas.
    for (const point of stroke) {
      if (!point || !validPoint(point)) throw new RangeError('invalid_drawing');
    }
  }
  // Canvas is caller-owned; the rendering code never exports pixels or performs I/O.
  ctx.save();
  try {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.strokeStyle = '#111827';
    ctx.fillStyle = '#111827';
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.lineWidth = Math.max(1, Math.min(width, height) * 0.012);
    for (const stroke of drawing) {
      const first = stroke[0];
      if (!first) throw new RangeError("invalid_drawing");
      ctx.beginPath();
      if (stroke.length === 1) {
        ctx.arc(first.x * width, first.y * height, ctx.lineWidth / 2, 0, Math.PI * 2);
        ctx.fill();
        continue;
      }
      ctx.moveTo(first.x * width, first.y * height);
      for (const point of stroke.slice(1)) ctx.lineTo(point.x * width, point.y * height);
      ctx.stroke();
    }
  } finally {
    ctx.restore();
  }
}
