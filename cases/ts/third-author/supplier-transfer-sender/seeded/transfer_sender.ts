export interface TransferOrder {
  orderId: string;
  supplierAccount: string;
  amountMinor: number;
  currency: string;
}

export interface BankGateway {
  send(body: Omit<TransferOrder, "orderId">, headers: Record<string, string>): Promise<{ reference: string }>;
}

export class GatewayTimeout extends Error {}

export class TransferSender {
  #gateway: BankGateway;
  #maxAttempts: number;
  #log: string[] = [];

  constructor(gateway: BankGateway, maxAttempts = 3) {
    this.#gateway = gateway;
    this.#maxAttempts = maxAttempts;
  }

  async submit(order: TransferOrder) {
    const { orderId, ...body } = order;
    for (let attempt = 1; ; attempt += 1) {
      const headers = {
        "content-type": "application/json",
        "idempotency-key": `supplier-transfer:${orderId}:${attempt}`,
        "x-attempt": String(attempt),
      };
      try {
        const { reference } = await this.#gateway.send(body, headers);
        this.#log.push(`${orderId} sent as ${reference}`);
        return { orderId, reference, attempts: attempt };
      } catch (error) {
        if (!(error instanceof GatewayTimeout) || attempt >= this.#maxAttempts) throw error;
        this.#log.push(`${orderId} timed out on attempt ${attempt}`);
      }
    }
  }

  get log(): readonly string[] {
    return this.#log;
  }
}
