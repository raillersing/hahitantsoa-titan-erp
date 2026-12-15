/**
 * TS-013 mock only: consumes synthetic tablet fixtures, reuses visual geometry.
 * No USB, Wacom dependency, real capture, hardware capabilities, or evidence.
 */
import { VisualCapture } from '../capture/visualCapture';
import type { InkDrawing } from '../capture/visualInk';
import { parseVisualDeviceMessage } from './visualDeviceProtocol';

export type DeviceFixtureState = 'consent_required' | 'awaiting_device' | 'ready' | 'capturing'
  | 'finished' | 'cancelled' | 'disconnected' | 'failed' | 'disposed';

export class SyntheticVisualDevice {
  private readonly capture = new VisualCapture();
  private state: DeviceFixtureState = 'consent_required';
  private sequence = 0;
  private axes: Readonly<{ maxX: number; maxY: number }> | null = null;

  get status(): DeviceFixtureState { return this.state; }

  /** Explicit local opt-in for synthetic testing; not contractual consent. */
  authorize(): boolean {
    if (this.state !== 'consent_required') return false;
    this.capture.setConsent(true);
    this.state = 'awaiting_device';
    return true;
  }

  private terminate(state: 'cancelled' | 'disconnected' | 'failed' | 'disposed'): false {
    this.capture.setConsent(false);
    this.axes = null;
    this.state = state;
    return false;
  }

  /**
   * Strictly ordered, single-use fixture stream. Sequence checks detect ordering
   * errors within this instance, not cryptographic replay or identity attacks.
   */
  accept(raw: unknown): boolean {
    if (this.state === 'finished') {
      const message = parseVisualDeviceMessage(raw);
      if (message && message.sequence === this.sequence + 1 && message.type === 'disconnect') {
        return this.terminate('disconnected');
      }
      return false;
    }
    if (this.state !== 'awaiting_device' && this.state !== 'ready' && this.state !== 'capturing') return false;
    const message = parseVisualDeviceMessage(raw);
    if (!message || message.sequence !== this.sequence + 1) return this.terminate('failed');
    this.sequence = message.sequence;
    if (message.type === 'cancel') return this.terminate('cancelled');
    if (message.type === 'disconnect') return this.terminate('disconnected');
    if (message.type === 'connect') {
      if (this.state !== 'awaiting_device') return this.terminate('failed');
      this.axes = { maxX: message.maxX, maxY: message.maxY };
      this.state = 'ready';
      return true;
    }
    if (!this.axes || this.state === 'awaiting_device') return this.terminate('failed');
    if (message.type === 'finish') {
      if (this.state !== 'ready' || !this.capture.snapshot().hasVisual) return this.terminate('failed');
      this.state = 'finished';
      return true;
    }
    if (message.type !== 'down' && message.type !== 'move' && message.type !== 'up') return this.terminate('failed');
    if (message.x > this.axes.maxX || message.y > this.axes.maxY) return this.terminate('failed');
    const point = { x: message.x / this.axes.maxX, y: message.y / this.axes.maxY };
    if (message.type === 'down') {
      if (this.state !== 'ready' || !this.capture.begin(1, point)) return this.terminate('failed');
      this.state = 'capturing';
      return true;
    }
    if (this.state !== 'capturing') return this.terminate('failed');
    if (message.type === 'move') {
      if (!this.capture.move(1, point)) return this.terminate('failed');
      return true;
    }
    if (!this.capture.end(1, point)) return this.terminate('failed');
    this.state = 'ready';
    return true;
  }

  /** Detached visual-only geometry after explicit fixture completion. */
  preview(): InkDrawing | null {
    return this.state === 'finished' ? this.capture.snapshot().drawing : null;
  }

  revoke(): void {
    if (this.state !== 'disposed') this.terminate('cancelled');
  }

  dispose(): void { this.terminate('disposed'); }
}
