/** Adapter for a dedicated canvas only. No network, storage, clock or biometric data. */
import { VisualCapture, type CaptureSnapshot } from './visualCapture';
import { normalizePoint } from './visualInk';

export function bindVisualCapture(canvas: HTMLCanvasElement, onChange: (state: CaptureSnapshot) => void) {
  const capture = new VisualCapture();
  let activeId: number | null = null;
  let disposed = false;
  let activeBounds: DOMRect | null = null;
  const publish = () => onChange(capture.snapshot());
  const oldTouchAction = canvas.style.touchAction;
  canvas.style.touchAction = 'none';

  function release(): void {
    const id = activeId;
    activeId = null;
    activeBounds = null;
    if (id !== null && canvas.hasPointerCapture(id)) canvas.releasePointerCapture(id);
  }
  function cancelActive(): void {
    if (activeId !== null) capture.cancel(activeId);
    release();
  }
  function position(event: PointerEvent) {
    const bounds = canvas.getBoundingClientRect();
    if (activeBounds && (bounds.left !== activeBounds.left || bounds.top !== activeBounds.top
      || bounds.width !== activeBounds.width || bounds.height !== activeBounds.height)) return null;
    return normalizePoint(event.clientX, event.clientY, bounds);
  }
  function down(event: PointerEvent): void {
    if (disposed || activeId !== null || !event.isPrimary || event.button !== 0) return;
    const point = position(event);
    if (!point) return;
    if (!capture.begin(event.pointerId, point)) { publish(); return; }
    activeId = event.pointerId;
    activeBounds = canvas.getBoundingClientRect();
    try { canvas.setPointerCapture(event.pointerId); }
    catch { cancelActive(); publish(); return; }
    if (event.cancelable) event.preventDefault();
    publish();
  }
  function move(event: PointerEvent): void {
    if (disposed || event.pointerId !== activeId) return;
    const point = position(event);
    if (!point || !capture.move(event.pointerId, point)) cancelActive();
    if (event.cancelable) event.preventDefault();
    publish();
  }
  function up(event: PointerEvent): void {
    if (disposed || event.pointerId !== activeId) return;
    const point = position(event);
    if (point) capture.end(event.pointerId, point);
    else capture.cancel(event.pointerId);
    release();
    publish();
  }
  function cancel(event: PointerEvent): void {
    if (disposed || event.pointerId !== activeId) return;
    cancelActive();
    publish();
  }
  function keydown(event: KeyboardEvent): void {
    if (!disposed && event.key === 'Escape' && activeId !== null) {
      cancelActive();
      event.preventDefault();
      publish();
    }
  }
  function blur(): void { if (!disposed && activeId !== null) { cancelActive(); publish(); } }
  canvas.addEventListener('pointerdown', down);
  canvas.addEventListener('pointermove', move);
  canvas.addEventListener('pointerup', up);
  canvas.addEventListener('pointercancel', cancel);
  canvas.addEventListener('lostpointercapture', cancel);
  canvas.addEventListener('keydown', keydown);
  canvas.addEventListener('blur', blur);
  return {
    setConsent(allowed: boolean): void {
      if (disposed) return;
      if (!allowed) cancelActive();
      capture.setConsent(allowed);
      publish();
    },
    clear(): void { if (!disposed) { cancelActive(); capture.clear(); publish(); } },
    cancel(): void { if (!disposed) { cancelActive(); publish(); } },
    resize(): void { if (!disposed) { cancelActive(); publish(); } },
    dispose(): void {
      if (disposed) return;
      disposed = true;
      canvas.removeEventListener('pointerdown', down);
      canvas.removeEventListener('pointermove', move);
      canvas.removeEventListener('pointerup', up);
      canvas.removeEventListener('pointercancel', cancel);
      canvas.removeEventListener('lostpointercapture', cancel);
      canvas.removeEventListener('keydown', keydown);
      canvas.removeEventListener('blur', blur);
      cancelActive();
      capture.setConsent(false);
      canvas.style.touchAction = oldTouchAction;
      // Consumer must clear any retained preview when receiving this empty state.
      publish();
    },
  };
}
