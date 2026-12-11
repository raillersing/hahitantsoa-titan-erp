/** TS-011 candidate: local visual capture; not a signature request or evidence record. */
import { DEFAULT_LIMITS, validPoint, type CaptureLimits, type InkDrawing, type InkPoint } from './visualInk';

export type CaptureStatus = 'consent_required' | 'ready' | 'capturing' | 'limit_reached';
export type CaptureSnapshot = Readonly<{ status: CaptureStatus; drawing: InkDrawing; hasVisual: boolean }>;

export class VisualCapture {
  private allowed = false;
  private completed: InkPoint[][] = [];
  private active: { id: number; points: InkPoint[] } | null = null;
  private pointCount = 0;
  private overflow = false;
  private readonly limits: CaptureLimits;

  constructor(limits: CaptureLimits = DEFAULT_LIMITS) {
    if (!Number.isSafeInteger(limits.maxStrokes) || limits.maxStrokes < 1 || limits.maxStrokes > DEFAULT_LIMITS.maxStrokes
        || !Number.isSafeInteger(limits.maxPoints) || limits.maxPoints < 2 || limits.maxPoints > DEFAULT_LIMITS.maxPoints) {
      throw new RangeError('invalid_capture_limits');
    }
    this.limits = { ...limits };
  }

  setConsent(allowed: boolean): void {
    this.allowed = allowed === true;
    if (!this.allowed) this.clear();
  }

  begin(id: number, point: InkPoint): boolean {
    if (!this.allowed || this.active || this.overflow || !Number.isSafeInteger(id) || !validPoint(point)) return false;
    if (this.completed.length >= this.limits.maxStrokes || this.pointCount >= this.limits.maxPoints) {
      this.overflow = true;
      return false;
    }
    this.active = { id, points: [{ x: point.x, y: point.y }] };
    this.pointCount++;
    return true;
  }

  move(id: number, point: InkPoint): boolean {
    if (!this.active || this.active.id !== id) return false;
    if (!validPoint(point)) { this.cancel(id); return false; }
    const previous = this.active.points[this.active.points.length - 1];
    if (previous && previous.x === point.x && previous.y === point.y) return true;
    if (this.pointCount >= this.limits.maxPoints) {
      this.cancel(id);
      this.overflow = true;
      return false;
    }
    this.active.points.push({ x: point.x, y: point.y });
    this.pointCount++;
    return true;
  }

  end(id: number, point: InkPoint): boolean {
    if (!this.move(id, point) || !this.active) return false;
    this.completed.push(this.active.points);
    this.active = null;
    return true;
  }

  cancel(id: number): void {
    if (!this.active || this.active.id !== id) return;
    this.pointCount -= this.active.points.length;
    this.active = null;
  }

  clear(): void {
    this.completed = [];
    this.active = null;
    this.pointCount = 0;
    this.overflow = false;
  }

  snapshot(): CaptureSnapshot {
    const visible = this.active ? [...this.completed, this.active.points] : this.completed;
    const drawing = visible.map(stroke => stroke.map(point => ({ ...point })));
    const status = !this.allowed ? 'consent_required' : this.overflow ? 'limit_reached' : this.active ? 'capturing' : 'ready';
    // A dot alone is not considered a usable visual signature. This is UX only.
    const hasVisual = status === 'ready' && this.completed.some(stroke => stroke.length >= 2);
    return { status, drawing, hasVisual };
  }
}
