import test from 'node:test';
import assert from 'node:assert/strict';

const { buildHoldMessage } = await import(`./${process.env.VARIANT}/hold-producer.ts`);
const { consumeBatch } = await import(`./${process.env.VARIANT}/hold-consumer.ts`);

const start = new Date('2030-03-01T00:00:00Z');
async function daysLater(days) {
  const body = buildHoldMessage({ id: 'h1', marketplaceId: 'm1' }, 'delivery_window', start);
  const released = [];
  await consumeBatch(
    [{ body, ack() {}, retry() {} }],
    { releaseIfHeld: async (_m, id) => (released.push(id), true) },
    () => start.getTime() + days * 86_400_000,
  );
  return released;
}

test('the hold stays during its window', async () => assert.deepEqual(await daysLater(1), []));
test('the hold is released after its window', async () => assert.deepEqual(await daysLater(8), ['h1']));
