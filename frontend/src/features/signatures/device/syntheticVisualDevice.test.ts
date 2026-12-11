import { describe, expect, it } from 'vitest';
import { parseVisualDeviceMessage, MAX_FIXTURE_MESSAGES } from './visualDeviceProtocol';
import { SyntheticVisualDevice } from './syntheticVisualDevice';

function msg(sequence: number, type: string, fields: Record<string, unknown> = {}) {
  return JSON.stringify({ version: 1, sequence, type, ...fields });
}
const connect = (sequence = 1) => msg(sequence, 'connect', { maxX: 1000, maxY: 500 });
const point = (sequence: number, type: string, x = 100, y = 200) => msg(sequence, type, { x, y });

function ready() {
  const device = new SyntheticVisualDevice();
  expect(device.authorize()).toBe(true);
  expect(device.accept(connect())).toBe(true);
  return device;
}
function finished() {
  const device = ready();
  expect(device.accept(point(2, 'down'))).toBe(true);
  expect(device.accept(point(3, 'move', 400, 250))).toBe(true);
  expect(device.accept(point(4, 'up', 800, 400))).toBe(true);
  expect(device.accept(msg(5, 'finish'))).toBe(true);
  return device;
}

describe('bounded in-process visual device fixture protocol', () => {
  it('parses an exact versioned geometry message', () => {
    expect(parseVisualDeviceMessage(point(2, 'down'))).toEqual({
      version: 1, sequence: 2, type: 'down', x: 100, y: 200,
    });
  });
  it.each([
    null, {}, 'not json', '[]', 'null', ' '.repeat(257),
    msg(1, 'connect', { maxX: 0, maxY: 1 }),
    msg(1, 'connect', { maxX: 1, maxY: 1_000_001 }),
    msg(1, 'down', { x: 1.5, y: 2 }),
    msg(1, 'down', { x: -1, y: 2 }),
    msg(1, 'down', { x: 1, y: 2, pressure: 0.7 }),
    msg(1, 'down', { x: 1, y: 2, timestamp: 5 }),
    msg(1, 'finish', { signature: 'fake' }),
    msg(1, 'unknown'),
    msg(0, 'finish'),
    msg(MAX_FIXTURE_MESSAGES + 1, 'finish'),
    msg(1, 'finish', { version: 2 }),
  ])('rejects invalid or nonvisual input %#', raw => {
    expect(parseVisualDeviceMessage(raw)).toBeNull();
  });
});

describe('synthetic tablet lifecycle', () => {
  it('requires explicit opt-in and refuses reconnection within one instance', () => {
    const device = new SyntheticVisualDevice();
    expect(device.accept(connect())).toBe(false);
    expect(device.status).toBe('consent_required');
    expect(device.authorize()).toBe(true);
    expect(device.authorize()).toBe(false);
    expect(device.accept(connect())).toBe(true);
    expect(device.accept(connect(2))).toBe(false);
    expect(device.status).toBe('failed');
    expect(device.preview()).toBeNull();
  });
  it('produces detached normalized geometry only after completion', () => {
    const device = finished();
    expect(device.status).toBe('finished');
    expect(device.preview()).toEqual([[{ x: 0.1, y: 0.4 }, { x: 0.4, y: 0.5 }, { x: 0.8, y: 0.8 }]]);
    expect(device.preview()).not.toBe(device.preview());
    expect(device.accept(msg(6, 'finish'))).toBe(false);
  });
  it.each([point(1, 'down'), point(3, 'down'), point(2, 'move'), point(2, 'up'),
    point(2, 'down', 1001, 1), point(2, 'down', 1, 501), msg(2, 'finish')])(
    'rejects sequence, bounds or transition error %#', raw => {
      const device = ready();
      expect(device.accept(raw)).toBe(false);
      expect(device.status).toBe('failed');
      expect(device.preview()).toBeNull();
      expect(device.accept(point(2, 'down'))).toBe(false);
    },
  );
  it('refuses finish while pen is down', () => {
    const device = ready();
    device.accept(point(2, 'down'));
    expect(device.accept(msg(3, 'finish'))).toBe(false);
    expect(device.preview()).toBeNull();
  });
  it('rejects dot-only completion', () => {
    const device = ready();
    device.accept(point(2, 'down'));
    device.accept(point(3, 'up'));
    expect(device.accept(msg(4, 'finish'))).toBe(false);
    expect(device.status).toBe('failed');
  });
  it.each(['disconnect', 'cancel'])('clears the drawing on %s during capture', type => {
    const device = ready();
    device.accept(point(2, 'down'));
    expect(device.accept(msg(3, type))).toBe(false);
    expect(device.status).toBe(type === 'disconnect' ? 'disconnected' : 'cancelled');
    expect(device.preview()).toBeNull();
    expect(device.authorize()).toBe(false);
  });
  it('clears completed preview on disconnect', () => {
    const device = finished();
    device.accept(msg(6, 'disconnect'));
    expect(device.preview()).toBeNull();
    expect(device.status).toBe('disconnected');
  });
  it('clears completed preview on revocation and disposal', () => {
    const device = finished();
    device.revoke();
    expect(device.preview()).toBeNull();
    device.dispose();
    device.revoke();
    expect(device.status).toBe('disposed');
  });
  it('isolates a second synthetic device', () => {
    const first = finished();
    const second = ready();
    expect(second.preview()).toBeNull();
    second.dispose();
    expect(first.preview()).not.toBeNull();
  });
});
