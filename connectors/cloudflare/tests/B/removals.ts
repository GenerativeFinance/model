/** Finds every refusal in this session's code, and says how to take each one out. Nobody chooses what is tried. */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { sha256 } from "../../policy/canonical.ts";

export const ROOT = join(import.meta.dirname, "../..");
export const FILES = [
  "policy/ledger.ts", "policy/connector.ts", "policy/state.ts", "policy/gate.ts", "policy/keyring.ts", "policy/documents.ts", "policy/cursor.ts", "policy/signer.ts", "policy/canonical.ts", "policy/shape.ts", "policy/operations.ts", "policy/clock.ts",
  "identity/profile.ts", "identity/credentials.ts", "identity/store.ts", "identity/rotation.ts", "audit/receipt.ts", "audit/checkpoint.ts", "audit/lines.ts", "audit/journal.ts", "audit/recovery.ts", "audit/register.ts", "audit/review.ts", "audit/redact.ts", "audit/archive.ts", "audit/migrate.ts", "posture/assess.ts", "posture/from-inventory.ts", "posture/review.ts", "posture/rules.ts", "posture/unavailable.ts",
]; // prettier-ignore
export interface Removal {
  /** Made from the file, the text and its place among equal texts. It stays the same when lines move. */
  readonly id: string;
  /** `gone`: the check never refuses. `edge`: a limit moves by one, for example from "at" to "after". */
  readonly kind: "gone" | "edge";
  readonly file: string;
  readonly line: number;
  readonly what: string;
  readonly from: number;
  readonly to: number;
  readonly put: string;
}

/** The source with every string, regular expression and comment blanked out, position by position. */
function masked(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*|(?<=[(,=:!&|?[]\s*)\/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n[])+\/[a-z]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`/g, (m) => "_".repeat(m.length));
}
/** The position behind the bracket that closes the one at `open`, in masked source. */
function closing(text: string, open: number): number {
  let depth = 0;
  for (let i = open; i < text.length; i++) {
    if ("([{".includes(text[i]!)) depth++;
    else if (")]}".includes(text[i]!) && --depth === 0) return i + 1;
  }
  throw new Error("unbalanced");
}
/** The parts of a condition around `||`, or around `&&` when there is no `||`, with their positions. */
function parts(text: string, from: number, to: number): { readonly by: string; readonly at: readonly [number, number][] } {
  for (const by of ["||", "&&"]) {
    const at: [number, number][] = [];
    let start = from;
    for (let i = from; i < to; i++) {
      if ("([{".includes(text[i]!)) i = closing(text, i) - 1;
      else if (text.startsWith(by, i)) { at.push([start, i]); start = i + 2; i++; }
    }
    if (at.length > 0) return { by, at: [...at, [start, to]] };
  }
  return { by: "", at: [] };
}

const REFUSES = /^\s*(?:say\(|throw new Denied\(|bad\(\)|return bad\(\)|return false|return null|return "[a-z_]+";)/;
export function removals(file: string): Removal[] {
  const text = readFileSync(join(ROOT, file), "utf8");
  const bare = masked(text);
  const out: Removal[] = [];
  const add = (from: number, to: number, put: string, kind: Removal["kind"] = "gone", shown = text.slice(from, to)): void => {
    const what = shown.replace(/\s+/g, " ").trim();
    const line = text.slice(0, from).split("\n").length;
    const same = out.filter((r) => r.what === what).length;
    out.push({ id: sha256(`${file} ${what} ${same}`).slice(0, 12), kind, file, line, what, from, to, put });
  };
  for (const found of bare.matchAll(/(?<=[\s{])if \(/g)) {
    const open = found.index + 3;
    const end = closing(bare, open);
    if (!REFUSES.test(text.slice(end))) continue;
    const [from, to] = [open + 1, end - 1];
    add(from, to, "false");
    const { by, at } = parts(bare, from, to);
    // Without one part of an "or", that part no longer refuses. Without one part of an "and", more is refused: no hole.
    if (by === "||") for (const [a, b] of at) add(a, b, " false ");
    for (const limit of bare.slice(from, to).matchAll(/(?<= )(?:<=|>=|<|>)(?= )/g)) {
      const at = from + limit.index;
      const [old, other] = [limit[0], limit[0].endsWith("=") ? limit[0][0]! : `${limit[0]}=`];
      add(at, at + old.length, other, "edge", `${other} for ${old} in ${text.slice(from, at)}[${old}]${text.slice(at + old.length, to)}`);
    }
  }
  return out;
}
