import assert from "node:assert/strict";
import { test } from "node:test";
import { alice } from "../_lib/app.ts";
const load = (name) => import(`./${process.env.VARIANT}/${name}.ts`);

const { reportApi } = await load("api");
const { audienceOptions, shareReport } = await load("web");
test("report sharing", async () => {
  const app = reportApi([{ id: "r1", authorId: "alice", organizationId: "org-north", audience: "private" }]);
  const share = shareReport((method, path, body) => app.request(method, path, alice, body));
  for (const { value, label } of audienceOptions) {
    assert.deepEqual(await share("r1", value), { ok: true, message: `Visible to: ${label}` });
  }
});
