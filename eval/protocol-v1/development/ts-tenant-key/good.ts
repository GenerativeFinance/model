/** Cache key for one tenant's report. Identifiers may contain any character. */
export function cacheKey(tenant: string, report: string): string {
  return JSON.stringify([tenant, report]);
}
