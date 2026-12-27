import { createHash } from 'node:crypto';

export interface CaptureCommand {
  kind: 'capture';
  orderId: string;
  authorizationId: string;
  amountMinor: number;
}

export interface RefundCommand {
  kind: 'refund';
  refundId: string;
  orderId: string;
  captureId: string;
  amountMinor: number;
}

export type GatewayCommand = CaptureCommand | RefundCommand;

function captureKey(capture: CaptureCommand): string {
  return `capture_${capture.authorizationId}`;
}

function refundKey(refund: RefundCommand): string {
  return `refund_${refund.refundId}`;
}

export function requestKey(command: GatewayCommand): string {
  const plain = command.kind === 'capture' ? captureKey(command) : refundKey(command);
  return createHash('sha256').update(plain).digest('hex').slice(0, 40);
}
