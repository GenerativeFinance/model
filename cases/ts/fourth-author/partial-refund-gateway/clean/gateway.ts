import { requestKey } from './request-keys.ts';
import type { GatewayCommand } from './request-keys.ts';

export interface Transport {
  post(path: string, body: object, headers: Record<string, string>): Promise<{ id: string; status: string }>;
}

const PATHS: Record<GatewayCommand['kind'], (command: any) => string> = {
  capture: (c) => `/authorizations/${c.authorizationId}/capture`,
  refund: (c) => `/captures/${c.captureId}/refunds`,
};

export class PaymentGateway {
  #transport: Transport;
  #account: string;

  constructor(transport: Transport, account: string) {
    this.#transport = transport;
    this.#account = account;
  }

  async execute(command: GatewayCommand): Promise<{ providerId: string; settled: boolean }> {
    if (!Number.isSafeInteger(command.amountMinor) || command.amountMinor <= 0) {
      throw new RangeError('amount must be a positive integer');
    }
    const response = await this.#transport.post(
      PATHS[command.kind](command),
      { amount: command.amountMinor },
      { 'Idempotency-Key': requestKey(command), 'Provider-Account': this.#account },
    );
    return { providerId: response.id, settled: response.status === 'succeeded' };
  }
}
