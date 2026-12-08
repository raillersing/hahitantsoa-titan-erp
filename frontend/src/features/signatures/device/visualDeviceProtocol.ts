/**
 * TS-014 preliminary in-process fixture protocol. NOT an authenticated bridge,
 * Wacom SDK protocol, pairing mechanism or public API. Do not accept network input.
 */
export const MAX_FIXTURE_MESSAGES = 16_384;
const MAX_MESSAGE_CHARS = 256;
const MAX_AXIS = 1_000_000;

type Envelope = Readonly<{ version: 1; sequence: number }>;
export type VisualDeviceMessage =
  | (Envelope & Readonly<{ type: 'connect'; maxX: number; maxY: number }>)
  | (Envelope & Readonly<{ type: 'down' | 'move' | 'up'; x: number; y: number }>)
  | (Envelope & Readonly<{ type: 'finish' | 'cancel' | 'disconnect' }>);

function integer(value: unknown, minimum: number, maximum: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum && value <= maximum;
}

function exactKeys(record: Record<string, unknown>, extra: readonly string[]): boolean {
  const keys = ['version', 'sequence', 'type', ...extra];
  return Object.keys(record).length === keys.length
    && keys.every(key => Object.prototype.hasOwnProperty.call(record, key));
}

/** Bounded synthetic JSON fixture; never preserve unknown or biometric fields. */
export function parseVisualDeviceMessage(raw: unknown): VisualDeviceMessage | null {
  if (typeof raw !== 'string' || raw.length === 0 || raw.length > MAX_MESSAGE_CHARS) return null;
  let parsed: unknown;
  try { parsed = JSON.parse(raw); } catch { return null; }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
  const record = parsed as Record<string, unknown>;
  if (record.version !== 1 || !integer(record.sequence, 1, MAX_FIXTURE_MESSAGES)) return null;
  const envelope = { version: 1 as const, sequence: record.sequence };
  switch (record.type) {
    case 'connect':
      if (!exactKeys(record, ['maxX', 'maxY'])
        || !integer(record.maxX, 1, MAX_AXIS) || !integer(record.maxY, 1, MAX_AXIS)) return null;
      return { ...envelope, type: 'connect', maxX: record.maxX, maxY: record.maxY };
    case 'down':
    case 'move':
    case 'up':
      if (!exactKeys(record, ['x', 'y'])
        || !integer(record.x, 0, MAX_AXIS) || !integer(record.y, 0, MAX_AXIS)) return null;
      return { ...envelope, type: record.type, x: record.x, y: record.y };
    case 'finish':
    case 'cancel':
    case 'disconnect':
      if (!exactKeys(record, [])) return null;
      return { ...envelope, type: record.type };
    default:
      return null;
  }
}
