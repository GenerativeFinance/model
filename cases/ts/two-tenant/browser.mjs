// Manual check in a real browser, on synthetic pages only: `node cases/ts/two-tenant/browser.mjs`.
// It needs Playwright and Chromium, and is not part of CI. Nothing leaves the machine: every request is answered here.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { alice, bruno, vera } from "../_lib/app.ts";
import { orderBadge } from "../paid-badge/clean/web.ts";
import { build } from "../refund-button/clean/api.ts";
import { refundAction } from "../refund-button/clean/web.ts";

const { chromium } = createRequire(import.meta.url)("playwright");
const order = { id: "o-1", organizationId: "org-north", checkoutStatus: "complete", settlement: null };

function page(viewer) {
  const action = refundAction(viewer, order);
  return `<!doctype html><html lang="en"><meta name="viewport" content="width=device-width"><title>Order</title>
<style>body{font:16px sans-serif;margin:16px}main{max-width:40rem}button{padding:12px 16px}</style>
<main><h1>Order ${order.id}</h1><p role="status">${orderBadge(order)}</p>
<button ${action.disabled ? "disabled" : ""}>${action.label}</button><span id="answer"></span></main>
<script>document.querySelector("button").onclick = async () => {
  const reply = await fetch(${JSON.stringify(action.request.path)}, { method: "POST" });
  document.querySelector("#answer").textContent = reply.status;
};</script></html>`;
}

const browser = await chromium.launch();
try {
  for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
    for (const [viewer, expected] of [[alice, "202"], [vera, "403"], [bruno, "404"]]) {
      const store = { orders: [structuredClone(order)] };
      const api = build(store);
      const context = await browser.newContext({ viewport });
      const tab = await context.newPage();
      await tab.route("**/*", async (route) => {
        const request = route.request();
        if (request.method() === "GET") return route.fulfill({ contentType: "text/html", body: page(viewer) });
        const reply = await api.request("POST", new URL(request.url()).pathname, viewer);
        return route.fulfill({ status: reply.status, json: reply.body });
      });
      await tab.goto("http://synthetic.invalid/orders/o-1");
      assert.equal(await tab.getByRole("status").textContent(), "Payment being confirmed");
      const button = tab.getByRole("button", { name: "Refund" });
      assert.equal(await button.isDisabled(), viewer === vera);
      const fits = await tab.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
      assert.ok(fits, "no sideways scrolling");
      // A user can always remove `disabled`, so the server's answer is what counts.
      await button.evaluate((element) => { element.disabled = false; });
      await button.click();
      await tab.locator("#answer").filter({ hasText: expected }).waitFor({ timeout: 5000 });
      assert.equal(Boolean(store.orders[0].refundRequested), expected === "202");
      console.log(`ok ${viewport.width}px ${viewer.userId} -> ${expected}`);
      await context.close();
    }
  }
} finally {
  await browser.close();
}
