import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { VisualSignaturePreview } from './VisualSignaturePreview';

function context() {
  return {
    save: vi.fn(), restore: vi.fn(), setTransform: vi.fn(), clearRect: vi.fn(),
    beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(),
    arc: vi.fn(), fill: vi.fn(),
  };
}
let ctx: ReturnType<typeof context>;
beforeEach(() => {
  ctx = context();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
function setup() {
  const view = render(<VisualSignaturePreview />);
  const canvas = screen.getByLabelText<HTMLCanvasElement>('Zone de dessin');
  let held: number | null = null;
  canvas.setPointerCapture = id => { held = id; };
  canvas.hasPointerCapture = id => held === id;
  canvas.releasePointerCapture = () => { held = null; };
  vi.spyOn(canvas, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 900, 300));
  const consent = screen.getByRole<HTMLInputElement>('checkbox');
  function pointer(type: string, clientX: number, clientY: number) {
    fireEvent(canvas, new PointerEvent(type, {
      pointerId: 1, pointerType: 'mouse', button: 0, isPrimary: true,
      clientX, clientY, bubbles: true, cancelable: true,
    }));
  }
  return { view, canvas, consent, pointer };
}

describe('isolated visual preview', () => {
  it('is initially disabled for drawing and never offers contract submission', () => {
    const { canvas, consent, pointer } = setup();
    expect(consent.checked).toBe(false);
    expect(canvas.tabIndex).toBe(-1);
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Effacer le dessin' }).disabled).toBe(true);
    pointer('pointerdown', 10, 10);
    pointer('pointerup', 80, 80);
    expect(ctx.stroke).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: /signer|valider|confirmer/i })).toBeNull();
  });
  it('renders a consented synthetic stroke, then clears it', () => {
    const { consent, canvas, pointer } = setup();
    fireEvent.click(consent);
    expect(canvas.tabIndex).toBe(0);
    pointer('pointerdown', 10, 10);
    pointer('pointerup', 80, 80);
    expect(ctx.stroke).toHaveBeenCalled();
    expect(screen.getByRole('status').textContent).toContain('sans valeur de signature');
    fireEvent.click(screen.getByRole('button', { name: 'Effacer le dessin' }));
    expect(screen.getByRole('status').textContent).not.toContain('Dessin visible');
    expect(ctx.clearRect).toHaveBeenLastCalledWith(0, 0, 900, 300);
  });
  it('revokes consent and clears preview without sending any payload', () => {
    const { consent, pointer, canvas } = setup();
    fireEvent.click(consent);
    pointer('pointerdown', 10, 10);
    pointer('pointerup', 80, 80);
    fireEvent.click(consent);
    expect(consent.checked).toBe(false);
    expect(canvas.tabIndex).toBe(-1);
    expect(screen.getByRole('status').textContent).toContain('Autorisez');
  });
  it('cancels an active stroke via Escape', () => {
    const { consent, pointer, canvas } = setup();
    fireEvent.click(consent);
    pointer('pointerdown', 10, 10);
    expect(screen.getByRole('status').textContent).toContain('Tracé en cours');
    fireEvent.keyDown(canvas, { key: 'Escape' });
    pointer('pointerup', 80, 80);
    expect(ctx.stroke).not.toHaveBeenCalled();
    expect(screen.getByRole('status').textContent).not.toContain('Dessin visible');
  });
  it('clears pixels on unmount', () => {
    const { view, consent, pointer } = setup();
    fireEvent.click(consent);
    pointer('pointerdown', 10, 10);
    pointer('pointerup', 80, 80);
    view.unmount();
    expect(ctx.clearRect).toHaveBeenLastCalledWith(0, 0, 900, 300);
  });
  it('fails closed when canvas is unavailable', () => {
    vi.mocked(HTMLCanvasElement.prototype.getContext).mockReturnValue(null);
    render(<VisualSignaturePreview />);
    expect(screen.getByRole<HTMLInputElement>('checkbox').disabled).toBe(true);
    expect(screen.getByRole('status').textContent).toContain('indisponible');
  });
});
