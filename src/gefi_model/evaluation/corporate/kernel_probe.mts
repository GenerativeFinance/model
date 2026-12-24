// Run the product's TypeScript kernels. Usage: node ... kernel_probe.mts <calc/src directory>, requests on stdin.
import { readFileSync } from "node:fs";
import { register } from "node:module";
import { pathToFileURL } from "node:url";

// The product imports "./x.js" for "./x.ts". Retry only that case.
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) {
  try { return await n(s, c); } catch (e) {
    if (/^\\.\\.?\\//.test(s) && s.endsWith(".js")) return n(s.slice(0, -3) + ".ts", c);
    throw e; } }`));
const root = pathToFileURL(process.argv[2] + "/");
const { planRunway } = await import(new URL("runway.ts", root).href);
const { formatMoney } = await import(new URL("cash-flow.ts", root).href);
const wc = await import(new URL("working-capital.ts", root).href);
const calls: Record<string, (a: any) => unknown> = {
  runway: planRunway, working_capital: wc.workingCapitalPeriod, collections: wc.scheduleCollections,
  forecast: wc.forecastWorkingCapital, ratio: (a) => wc.ratioDays(a.opening, a.closing, a.flow, a.days),
  format: (a) => formatMoney(a.amountMinor, a.currency, a.minorDigits, a.displayCurrency),
};
const answers = (JSON.parse(readFileSync(0, "utf8")) as Array<{ op: string; input: unknown }>).map(({ op, input }) => {
  try {
    return { value: calls[op](input) };
  } catch (error) {
    return { error: (error as { code?: string }).code ?? `CRASH:${(error as Error).name}` };
  }
});
process.stdout.write(JSON.stringify(answers));
