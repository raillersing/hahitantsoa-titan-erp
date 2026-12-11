import { describe, expect, it } from 'vitest';
import { VisualCapture, type CaptureSnapshot } from './visualCapture';
import { encodeNativeVisualSubmission, VISUAL_SUBMISSION_VERSION } from './nativeVisualSubmission';
import { DEFAULT_LIMITS } from './visualInk';

const scope = { sessionId: '12345678-1234-4234-8234-123456789abc', documentSha256: 'a'.repeat(64) };
const a = { x: 0.1, y: 0.2 };
const b = { x: 0.8, y: 0.9 };
function ready() {
  const capture = new VisualCapture();
  capture.setConsent(true);
  capture.begin(1, a);
  capture.end(1, b);
  return capture;
}

describe('native visual submission wire contract', () => {
  it('encodes only the server-bound visual geometry and strips extra metadata', () => {
    const snapshot: CaptureSnapshot = {
      status: 'ready', hasVisual: true,
      drawing: [[{ ...a, pressure: 0.4 } as typeof a, { ...b, time: 100 } as typeof b]],
    };
    expect(JSON.parse(encodeNativeVisualSubmission(snapshot, scope))).toEqual({
      version: VISUAL_SUBMISSION_VERSION,
      session_id: scope.sessionId,
      document_sha256: scope.documentSha256,
      strokes: [[a, b]],
    });
    expect(JSON.parse(encodeNativeVisualSubmission(ready().snapshot(), scope))).toEqual(
      JSON.parse(encodeNativeVisualSubmission(snapshot, scope)),
    );
  });
  it('refuses revoked, empty, active or incomplete capture', () => {
    const capture = ready();
    capture.setConsent(false);
    expect(() => encodeNativeVisualSubmission(capture.snapshot(), scope)).toThrow();
    capture.setConsent(true);
    expect(() => encodeNativeVisualSubmission(capture.snapshot(), scope)).toThrow();
    capture.begin(1, a);
    capture.move(1, b);
    expect(() => encodeNativeVisualSubmission(capture.snapshot(), scope)).toThrow();
    capture.cancel(1);
    expect(() => encodeNativeVisualSubmission(capture.snapshot(), scope)).toThrow();
  });
  it.each([
    { ...scope, sessionId: 'unknown' },
    { ...scope, sessionId: '00000000-0000-0000-0000-000000000000' },
    { ...scope, documentSha256: 'bad' },
  ])('rejects malformed scope', invalidScope => {
    expect(() => encodeNativeVisualSubmission(ready().snapshot(), invalidScope)).toThrow();
  });
  it.each([
    [],
    [[]],
    [[a]],
    [[a, a]],
    [[a, { x: NaN, y: 0 }]],
    [[a, { x: 1.1, y: 0 }]],
    Array.from({ length: DEFAULT_LIMITS.maxStrokes + 1 }, () => [a, b]),
    [Array.from({ length: DEFAULT_LIMITS.maxPoints + 1 }, () => a)],
  ].map(drawing => ({ drawing })))('rejects invalid geometry even if the status was forged', ({ drawing }) => {
    const snapshot: CaptureSnapshot = { status: 'ready', hasVisual: true, drawing };
    expect(() => encodeNativeVisualSubmission(snapshot, scope)).toThrow();
  });
  it.each([0, 1, 2])('rejects a missing stroke at index %i', index => {
    const drawing = [[a, b], [a, b], [a, b]];
    delete drawing[index];
    const snapshot: CaptureSnapshot = { status: 'ready', hasVisual: true, drawing };
    expect(() => encodeNativeVisualSubmission(snapshot, scope)).toThrow('signature_capture_invalid');
  });
  it('collapses duplicate points without modifying the snapshot', () => {
    const snapshot: CaptureSnapshot = { status: 'ready', hasVisual: true, drawing: [[a, a, b]] };
    expect(JSON.parse(encodeNativeVisualSubmission(snapshot, scope)).strokes).toEqual([[a, b]]);
    expect(snapshot.drawing).toEqual([[a, a, b]]);
  });
});
