import { calculateSessionRun } from "../m8/model-workspace.ts";

const MONEY = new Set(["A-01", "A-02", "A-05"]);
const GROUPED = /^-?\d{1,3}(?:,\d{3})+(?:\.\d+)?$/;

/** Remove commas only where they group a dollar amount in threes. The shared parser refuses any other comma or space. */
export function calculateRunwayForm(values: Record<string, string>, sequence: number) {
  const raw = Object.fromEntries(Object.entries(values).map(([id, text]) => {
    const entry = text.trim();
    return [id, MONEY.has(id) && GROUPED.test(entry) ? entry.replaceAll(",", "") : entry];
  }));
  return calculateSessionRun(raw, sequence);
}
