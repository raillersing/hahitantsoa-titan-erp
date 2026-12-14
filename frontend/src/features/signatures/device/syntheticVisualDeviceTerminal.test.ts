import { describe, expect, it } from 'vitest';
import { SyntheticVisualDevice } from './syntheticVisualDevice';

const message = (sequence: number, type: string, fields: Record<string, unknown> = {}) =>
  JSON.stringify({ version: 1, sequence, type, ...fields });

function finished() {
  const device = new SyntheticVisualDevice();
  expect(device.authorize()).toBe(true);
  expect(device.accept(message(1, 'connect', { maxX: 100, maxY: 100 }))).toBe(true);
  expect(device.accept(message(2, 'down', { x: 10, y: 20 }))).toBe(true);
  expect(device.accept(message(3, 'up', { x: 80, y: 70 }))).toBe(true);
  expect(device.accept(message(4, 'finish'))).toBe(true);
  expect(device.preview()).not.toBeNull();
  return device;
}

describe('completed synthetic fixture invalidation', () => {
  it.each([
    { raw: message(5, 'cancel'), status: 'cancelled' },
    { raw: message(5, 'disconnect'), status: 'disconnected' },
    { raw: message(4, 'finish'), status: 'failed' },
    { raw: message(5, 'finish'), status: 'failed' },
    { raw: message(6, 'disconnect'), status: 'failed' },
    { raw: 'not-json', status: 'failed' },
    { raw: message(5, 'down', { x: 10, y: 20 }), status: 'failed' },
    { raw: message(5, 'connect', { maxX: 100, maxY: 100 }), status: 'failed' },
    { raw: message(5, 'disconnect', { mode: 'native' }), status: 'failed' },
  ])('clears completed preview on $raw', ({ raw, status }) => {
    const device = finished();
    expect(device.accept(raw)).toBe(false);
    expect(device.status).toBe(status);
    expect(device.preview()).toBeNull();
    expect(device.authorize()).toBe(false);
  });
});
