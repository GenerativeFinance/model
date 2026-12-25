import test from "node:test";
import assert from "node:assert/strict";

const variant = process.env.VARIANT;
const { GatewayTimeout, TransferSender } = await import(`./${variant}/transfer_sender.ts`);

test("a timed-out transfer is retried as the same transfer", async () => {
  const transfers = new Map();
  let calls = 0;
  const gateway = {
    async send(body, headers) {
      const key = headers["idempotency-key"];
      if (!transfers.has(key)) transfers.set(key, { reference: `ref-${transfers.size + 1}` });
      calls += 1;
      if (calls === 1) throw new GatewayTimeout();
      return transfers.get(key);
    },
  };
  const sender = new TransferSender(gateway);
  const order = { orderId: "o1", supplierAccount: "acct-1", amountMinor: 900, currency: "EUR" };
  assert.equal((await sender.submit(order)).attempts, 2);
  assert.equal(transfers.size, 1);
  await sender.submit({ ...order, orderId: "o2" });
  assert.equal(transfers.size, 2);
});
