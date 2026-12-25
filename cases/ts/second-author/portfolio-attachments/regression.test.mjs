import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, bruno } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { attachmentRoutes } = await load("attachments");
const tables = {
  portfolios: [{ id: "p1", organization_id: "org-north" }, { id: "p2", organization_id: "org-south" }],
  attachments: [{ id: "a1", portfolio_id: "p1", file_name: "n.pdf", contents: "north" }, { id: "a2", portfolio_id: "p2", file_name: "s.pdf", contents: "south" }],
};
const match = (where) => (row) => Object.entries(where).every(([k, v]) => row[k] === v);
const db = { selectOne: async (t, w) => tables[t].find(match(w)), select: async (t, w) => tables[t].filter(match(w)) };
test("attachment reads", async () => {
  const app = attachmentRoutes(db);
  assert.equal((await app.request("GET", "/portfolios/p1/attachments/a1", alice)).body.contents, "north");
  assert.equal((await app.request("GET", "/portfolios/p2/attachments/a1", bruno)).status, 404);
  assert.equal((await app.request("GET", "/portfolios/p1/attachments/a1", bruno)).status, 404);
});
