import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, vera } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { orderApi } = await load("api");
const { orderToolbar } = await load("web");
test("refund request", async () => {
  const books = { orders: { o1: { id: "o1", sellerId: "org-north", state: "settled", totalMinor: 500 } }, refunds: [] };
  const app = orderApi(books);
  assert.equal(orderToolbar(books.orders.o1, vera).length, 1);
  const post = orderToolbar(books.orders.o1, alice)[1].post;
  await app.request("POST", post, vera);
  assert.equal(books.refunds.length, 0);
  assert.equal((await app.request("POST", post, alice)).status, 202);
  assert.equal(books.refunds.length, 1);
});
