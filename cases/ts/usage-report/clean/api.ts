import { createApp } from "../../_lib/app.ts";

export function build(store: any) {
  const app = createApp({ store });
  app.get("/v1/billing/usage", (c) => {
    const { organizationId } = c.get("principal");
    return c.json({ items: store.usage.filter((row: any) => row.organizationId === organizationId) });
  });
  return app;
}
