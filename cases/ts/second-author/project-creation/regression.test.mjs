import assert from "node:assert/strict";
import { test } from "node:test";
import { alice, bruno } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { createProjectApp, ProjectStore } = await load("projects");
test("project ownership", async () => {
  const store = new ProjectStore();
  const app = createProjectApp(store);
  await app.request("POST", "/projects", bruno, { name: "Plant", organizationId: "org-north" });
  assert.equal(store.rows.filter((r) => r.organizationId === "org-north").length, 0);
  const own = await app.request("POST", "/projects", alice, { name: "Plant", organizationId: "org-north" });
  assert.equal(own.status, 201);
  assert.equal(own.body.organizationId, "org-north");
});
