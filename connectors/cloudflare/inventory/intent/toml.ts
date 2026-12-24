import { InventoryError } from "../errors.ts";
import { MAX_FILE_CHARS, MAX_PATH_CHARS, MAX_VALUES, type Located } from "./jsonc.ts";

type Table = Record<string, unknown>;

/**
 * The part of TOML that wrangler files use: tables, arrays of tables, dotted keys, strings, numbers, booleans, arrays
 * and inline tables. Dates and multi-line strings are refused, not misread.
 */
export function parseToml(text: string): Located {
  if (text.length > MAX_FILE_CHARS) throw new InventoryError("invalid", "file is too large");
  const lines = new Map<string, number>([["", 1]]);
  /** Inline tables and arrays written as values. TOML does not allow adding to them later. */
  const closed = new WeakSet<object>();
  const root: Table = {};
  const headers = new Set<string>();
  let table = root;
  let prefix = "";
  let position = 0;
  let line = 1;
  const fail = (message: string): never => {
    throw new InventoryError("invalid", `${message} at line ${line}`);
  };
  const take = (pattern: RegExp): string | null => {
    pattern.lastIndex = position;
    const match = pattern.exec(text);
    if (match === null) return null;
    for (const char of match[0]) if (char === "\n") line += 1;
    position += match[0].length;
    return match[0];
  };
  const spaces = (): void => void take(/[ \t]*/uy);
  const blank = (): void => void take(/(?:[ \t\r\n]|#[^\n]*)*/uy);
  const endOfLine = (): void => {
    spaces();
    if (take(/(?:#[^\n]*)?(?:\r?\n|$)/uy) === null) fail("unexpected input after a value");
  };
  const quoted = (): string | null => {
    if (text.startsWith('"""', position) || text.startsWith("'''", position)) fail("multi-line strings are not supported");
    const basic = take(/"(?:[^"\\\u0000-\u001f]|\\(?:["\\bfnrt]|u[0-9a-fA-F]{4}))*"/uy);
    if (basic !== null) return JSON.parse(basic) as string;
    return take(/'[^'\n]*'/uy)?.slice(1, -1) ?? null;
  };
  const key = (): string[] => {
    const parts: string[] = [];
    do {
      spaces();
      parts.push(quoted() ?? take(/[A-Za-z0-9_-]+/uy) ?? fail("malformed key"));
      spaces();
    } while (take(/\./uy) !== null);
    return parts;
  };
  const value = (path: string, depth: number): unknown => {
    if (depth > 32) fail("nesting is too deep");
    if (path.length > MAX_PATH_CHARS || lines.size >= MAX_VALUES) fail("file is too complex");
    lines.set(path, line);
    const string = quoted();
    if (string !== null) return string;
    if (take(/\[/uy) !== null) {
      const items: unknown[] = [];
      closed.add(items);
      for (;;) {
        blank();
        if (take(/\]/uy) !== null) return items;
        items.push(value(`${path}.${items.length}`, depth + 1));
        blank();
        if (take(/,/uy) === null && text[position] !== "]") fail("expected a comma or a closing bracket");
      }
    }
    if (take(/\{/uy) !== null) {
      const inline: Table = {};
      spaces();
      if (take(/\}/uy) !== null) {
        closed.add(inline);
        return inline;
      }
      for (;;) {
        const parts = key();
        if (take(/=/uy) === null) fail("expected an equals sign");
        spaces();
        assign(inline, parts, value(`${path}.${parts.join(".")}`, depth + 1));
        spaces();
        if (take(/\}/uy) !== null) {
          closed.add(inline);
          return inline;
        }
        if (take(/,/uy) === null) fail("expected a comma or a closing brace");
      }
    }
    const word = take(/[^\s,\]}#]+/uy) ?? fail("missing value");
    if (word === "true" || word === "false") return word === "true";
    const number = word.replaceAll("_", "");
    if (/^[+-]?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$/u.test(number)) return Number(number);
    return fail("unsupported value");
  };
  const assign = (target: Table, parts: readonly string[], item: unknown): void => {
    const last = parts.at(-1) as string;
    const owner = descend(target, parts.slice(0, -1));
    if (Object.hasOwn(owner, last)) fail("duplicate key");
    define(owner, last, item);
  };
  const descend = (target: Table, parts: readonly string[]): Table => {
    let current = target;
    for (const part of parts) {
      if (!Object.hasOwn(current, part)) define(current, part, {});
      let next = current[part];
      if (Array.isArray(next) && !closed.has(next)) next = next.at(-1);
      if (typeof next !== "object" || next === null || closed.has(next)) fail("key is already a value");
      current = next as Table;
    }
    return current;
  };

  /** Full path of a header. A table under `[[a]]` belongs to the newest entry, so `[a.b]` may appear once per entry. */
  const located = (parts: readonly string[]): string => {
    const path: string[] = [];
    let current: unknown = root;
    for (const part of parts) {
      path.push(part);
      current = typeof current === "object" && current !== null && Object.hasOwn(current, part) ? (current as Table)[part] : undefined;
      if (Array.isArray(current) && !closed.has(current)) {
        path.push(String(current.length - 1));
        current = current.at(-1);
      }
    }
    return path.join(".");
  };

  for (;;) {
    blank();
    if (position >= text.length) return { value: root, lines };
    if (take(/\[\[/uy) !== null) {
      const parts = key();
      if (take(/\]\]/uy) === null) fail("malformed table header");
      const owner = descend(root, parts.slice(0, -1));
      const last = parts.at(-1) as string;
      if (!Object.hasOwn(owner, last)) define(owner, last, []);
      const items = owner[last];
      if (!Array.isArray(items) || closed.has(items)) return fail("key is already a value");
      table = {};
      items.push(table);
      prefix = located(parts);
      lines.set(prefix, line);
      endOfLine();
    } else if (take(/\[/uy) !== null) {
      const parts = key();
      if (take(/\]/uy) === null) fail("malformed table header");
      table = descend(root, parts);
      prefix = located(parts);
      if (headers.has(prefix)) fail("duplicate table");
      headers.add(prefix);
      lines.set(prefix, line);
      endOfLine();
    } else {
      const parts = key();
      if (take(/=/uy) === null) fail("expected an equals sign");
      spaces();
      const path = prefix === "" ? parts.join(".") : `${prefix}.${parts.join(".")}`;
      assign(table, parts, value(path, 0));
      endOfLine();
    }
  }
}

/** `__proto__` is an ordinary key in a file. Plain assignment would change the prototype instead. */
function define(target: Table, name: string, value: unknown): void {
  Object.defineProperty(target, name, { value, writable: true, enumerable: true, configurable: true });
}
