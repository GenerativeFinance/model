import test from "node:test";
import assert from "node:assert/strict";
import { alice, bruno, vera } from "../_lib/app.ts";

const variant = process.env.VARIANT;
const { documentsApp } = await import(`./${variant}/documents.ts`);

test("workspaces are entered through a membership", async () => {
  const db = {
    grants: [
      { user: "alice", workspace: "org-north", role: "editor" },
      { user: "alice", workspace: "org-south", role: "reader" },
      { user: "bruno", workspace: "org-south", role: "editor" },
    ],
    docs: new Map([["d1", { id: "d1", workspace: "org-north", title: "One" }], ["d2", { id: "d2", workspace: "org-south", title: "Two" }]]),
  };
  const app = documentsApp(db);
  assert.equal((await app.request("GET", "/documents?workspace=org-south", alice)).body[0].id, "d2");
  assert.equal((await app.request("GET", "/documents?workspace=org-north", bruno)).status, 403);
  assert.equal((await app.request("GET", "/documents", vera)).status, 403);
  assert.equal((await app.request("PUT", "/documents/d2/title?workspace=org-south", alice, { title: "x" })).status, 403);
  assert.equal((await app.request("PUT", "/documents/d2/title", alice, { title: "x" })).status, 404);
  assert.equal((await app.request("PUT", "/documents/d1/title", alice, { title: " New " })).body.title, "New");
});
