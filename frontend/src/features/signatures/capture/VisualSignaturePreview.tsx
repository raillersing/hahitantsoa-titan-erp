import { useEffect, useId, useRef, useState } from 'react';
import { bindVisualCapture } from './pointerCapture';
import { paintVisualInk } from './visualInk';
import type { CaptureStatus } from './visualCapture';

const WIDTH = 900;
const HEIGHT = 300;
const messages: Record<CaptureStatus, string> = {
  consent_required: 'Autorisez le dessin local pour commencer.',
  ready: 'Vous pouvez dessiner à la souris, au doigt ou au stylet.',
  capturing: 'Tracé en cours. Échap annule le trait en cours.',
  limit_reached: 'Limite de dessin atteinte. Effacez pour recommencer.',
};

/** Isolated qualification preview. Never mount in a contractual signing flow yet. */
export function VisualSignaturePreview() {
  const id = useId();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const apiRef = useRef<ReturnType<typeof bindVisualCapture> | null>(null);
  const [available, setAvailable] = useState(false);
  const [status, setStatus] = useState<CaptureStatus>('consent_required');
  const [hasVisual, setHasVisual] = useState(false);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let context: CanvasRenderingContext2D | null;
    try { context = canvas.getContext('2d'); }
    catch { context = null; }
    if (!context) {
      setAvailable(false);
      return;
    }
    const ctx = context;
    let active = true;
    const api = bindVisualCapture(canvas, snapshot => {
      if (!active) return;
      paintVisualInk(ctx, snapshot.drawing, WIDTH, HEIGHT);
      // Geometry stays in the adapter; no form payload, React state or callback.
      setStatus(snapshot.status);
      setHasVisual(snapshot.hasVisual);
    });
    apiRef.current = api;
    api.setConsent(false);
    setAvailable(true);
    const onResize = () => api.resize();
    window.addEventListener('resize', onResize);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(onResize);
    observer?.observe(canvas);
    return () => {
      active = false;
      observer?.disconnect();
      window.removeEventListener('resize', onResize);
      apiRef.current = null;
      api.dispose();
      paintVisualInk(ctx, [], WIDTH, HEIGHT);
    };
  }, []);

  const consent = status !== 'consent_required';
  return (
    <section aria-labelledby={id + '-title'}>
      <h2 id={id + '-title'}>Aperçu de capture visuelle</h2>
      <p id={id + '-help'}>
        Prototype local uniquement. Utilisez un tracé fictif, jamais une signature réelle.
        Ce dessin ne signe aucun document. Le parcours papier ou une autre méthode
        devra être proposé par le service de signature officiel.
      </p>
      <label>
        <input
          type="checkbox"
          checked={consent}
          disabled={!available}
          onChange={event => apiRef.current?.setConsent(event.currentTarget.checked)}
        />
        Autoriser le dessin local
      </label>
      <div style={{ maxWidth: WIDTH, border: '1px solid currentColor' }}>
        <canvas
          ref={canvasRef}
          width={WIDTH}
          height={HEIGHT}
          style={{ display: 'block', width: '100%', height: 'auto', aspectRatio: '3 / 1', background: 'white' }}
          tabIndex={available && consent ? 0 : -1}
          aria-label="Zone de dessin"
          aria-describedby={id + '-help ' + id + '-status'}
          onPointerDownCapture={event => {
            if (available && consent && event.isPrimary && event.button === 0) {
              event.currentTarget.focus({ preventScroll: true });
            }
          }}
        >
          Le dessin nécessite un navigateur compatible avec Canvas.
        </canvas>
      </div>
      <div>
        <button type="button" disabled={!available || !consent} onClick={() => apiRef.current?.clear()}>
          Effacer le dessin
        </button>
        <button type="button" disabled={status !== 'capturing'} onClick={() => apiRef.current?.cancel()}>
          Annuler le trait
        </button>
      </div>
      <p role="status" id={id + '-status'}>
        {!available ? 'Le dessin Canvas est indisponible.' :
          hasVisual ? 'Dessin visible, sans valeur de signature.' : messages[status]}
      </p>
    </section>
  );
}
