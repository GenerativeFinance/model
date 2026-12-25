export function mayRun(store: any, organizationId: string, modelId: string, now: number) {
  return store.entitlements.some((e: any) => e.organizationId === organizationId && e.modelId === modelId &&
    e.state === "active" && Date.parse(e.validUntil) > now);
}
