/** Candidate TS-011 wire format aligned with native_visual_submission.py in PR #982.
 * Local encoding only; no HTTP, persistence, challenge consumption, or signature claim.
 */
import type { CaptureSnapshot } from './visualCapture';
import { DEFAULT_LIMITS, validPoint, type InkPoint } from './visualInk';

export const VISUAL_SUBMISSION_VERSION = 'titansign-visual-v1';
export const MAX_VISUAL_BODY_BYTES = 512 * 1024;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const SHA256 = /^[0-9a-f]{64}$/;
export type VisualSubmissionScope = Readonly<{ sessionId: string; documentSha256: string }>;

/** Only the server supplies the session and presented-document binding.
 * Its parser, policy, consent, challenge and authorization checks remain mandatory.
 */
export function encodeNativeVisualSubmission(snapshot: CaptureSnapshot, scope: VisualSubmissionScope): string {
  const invalid = () => new RangeError('signature_capture_invalid');
  if (snapshot.status !== 'ready' || snapshot.hasVisual !== true
      || typeof scope.sessionId !== 'string' || !UUID.test(scope.sessionId)
      || scope.sessionId === '00000000-0000-0000-0000-000000000000'
      || typeof scope.documentSha256 !== 'string' || !SHA256.test(scope.documentSha256)
      || !Array.isArray(snapshot.drawing) || snapshot.drawing.length < 1
      || snapshot.drawing.length > DEFAULT_LIMITS.maxStrokes) throw invalid();

  let count = 0;
  let hasLine = false;
  const strokes: InkPoint[][] = [];
  for (const stroke of snapshot.drawing) {
    if (!Array.isArray(stroke) || stroke.length < 1) throw invalid();
    count += stroke.length;
    if (count > DEFAULT_LIMITS.maxPoints) throw invalid();
    const points: InkPoint[] = [];
    for (const point of stroke) {
      if (!point || !validPoint(point)) throw invalid();
      const previous = points[points.length - 1];
      if (!previous || previous.x !== point.x || previous.y !== point.y) {
        // Never transmit pressure, timing, device identifiers or other metadata.
        points.push({ x: point.x, y: point.y });
      }
    }
    hasLine ||= points.length >= 2;
    strokes.push(points);
  }
  if (!hasLine) throw invalid();
  const body = JSON.stringify({
    version: VISUAL_SUBMISSION_VERSION,
    session_id: scope.sessionId,
    document_sha256: scope.documentSha256,
    strokes,
  });
  // All admitted output characters are ASCII, so length equals UTF-8 byte count.
  if (body.length > MAX_VISUAL_BODY_BYTES) throw invalid();
  return body;
}
