/** Finds `wrangler deploy` steps in a CI workflow by reading its text. Nothing is executed or expanded. */
import type { Evidence } from "./declaration.ts";

export interface DeployStep {
  /** Package filter or null when the command runs in the working directory. */
  readonly target: string | null;
  /** Concrete environments. A variable is expanded only to the choices the workflow itself lists. */
  readonly environments: readonly (string | null)[];
  readonly order: number;
  readonly at: Evidence;
}

export interface DeployWorkflow {
  readonly path: string;
  readonly steps: readonly DeployStep[];
  /** Commands whose environment could not be tied to a listed choice. */
  readonly unresolved: readonly Evidence[];
  readonly choices: readonly string[];
}

const COMMAND = /\bwrangler(?:@[\w.-]+)?\s+(?:pages\s+)?deploy\b([^\n#]*)/u;

export function readDeployWorkflow(path: string, text: string): DeployWorkflow {
  const lines = text.split("\n");
  const choices = choicesOf(lines);
  const steps: DeployStep[] = [];
  const unresolved: Evidence[] = [];
  for (let index = 0; index < lines.length; index += 1) {
    const first = index;
    let code = withoutComment(lines[index] as string);
    // A shell command goes on after a backslash at the end of the line.
    while (/\\\s*$/u.test(code) && index + 1 < lines.length) {
      index += 1;
      code = `${code.replace(/\\\s*$/u, " ")}${withoutComment(lines[index] as string).trim()}`;
    }
    // The title of a step may mention the command without running it.
    if (/^\s*(?:-\s+)?(?:name|description):/u.test(code)) continue;
    const match = COMMAND.exec(code);
    if (match === null || /--dry-run\b/u.test(code)) continue;
    const at = { path, line: first + 1 };
    const environment = /(?:^|\s)(?:--env|-e)(?:=|\s+)["']?([^\s"']+)["']?/u.exec(match[1] ?? "")?.[1] ?? null;
    let environments: readonly (string | null)[];
    if (environment === null) environments = [null];
    else if (/^[\w-]+$/u.test(environment)) environments = [environment];
    else environments = choices;
    if (environments.length === 0) unresolved.push(at);
    else steps.push({ target: /--filter[= ]\s*["']?([^\s"']+)["']?/u.exec(code)?.[1] ?? null, environments, order: steps.length + 1, at });
  }
  return { path, steps, unresolved, choices };
}

function withoutComment(line: string): string {
  return line.replace(/(^|\s)#.*$/u, "$1");
}

/** Values of the first `options:` list of a `type: choice` input. */
function choicesOf(lines: readonly string[]): readonly string[] {
  const start = lines.findIndex((line) => /^\s+options:\s*$/u.test(line));
  if (start < 0) return [];
  const found: string[] = [];
  for (const line of lines.slice(start + 1)) {
    const item = /^\s+-\s+"?([\w-]+)"?\s*$/u.exec(line)?.[1];
    if (item === undefined) break;
    found.push(item);
  }
  return found;
}
