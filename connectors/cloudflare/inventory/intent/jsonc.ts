import { InventoryError } from "../errors.ts";

export interface Located {
  readonly value: unknown;
  /** Line of each value by JSON path, such as `env.prod.d1_databases.0`. */
  readonly lines: ReadonlyMap<string, number>;
}

const MAX_DEPTH = 64;
/** Real files stay far below these. A line is kept for every value, so without limits a small file could cost much memory. */
export const MAX_FILE_CHARS = 1024 * 1024;
export const MAX_VALUES = 50_000;
export const MAX_PATH_CHARS = 1024;

/** Strict JSON plus comments and trailing commas. Duplicate keys are refused, because readers disagree on the winner. */
export function parseJsonc(text: string): Located {
  if (text.length > MAX_FILE_CHARS) throw new InventoryError("invalid", "file is too large");
  const lines = new Map<string, number>();
  let position = text.charCodeAt(0) === 0xfeff ? 1 : 0;
  let line = 1;
  const fail = (message: string): never => {
    throw new InventoryError("invalid", `${message} at line ${line}`);
  };
  const advance = (count: number): void => {
    for (let index = 0; index < count; index += 1) if (text[position + index] === "\n") line += 1;
    position += count;
  };
  const skip = (): void => {
    for (;;) {
      const rest = /[ \t\r\n]+|\/\/[^\n]*|\/\*[\s\S]*?\*\//uy;
      rest.lastIndex = position;
      const match = rest.exec(text);
      if (match === null) return;
      advance(match[0].length);
    }
  };
  const string = (): string => {
    const pattern = /"(?:[^"\\\u0000-\u001f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"/uy;
    pattern.lastIndex = position;
    const match = pattern.exec(text);
    if (match === null) return fail("malformed string");
    advance(match[0].length);
    return JSON.parse(match[0]) as string;
  };
  const value = (path: string, depth: number): unknown => {
    if (depth > MAX_DEPTH) fail("nesting is too deep");
    if (path.length > MAX_PATH_CHARS || lines.size >= MAX_VALUES) fail("file is too complex");
    skip();
    lines.set(path, line);
    const char = text[position];
    if (char === "{") {
      const object: Record<string, unknown> = {};
      advance(1);
      for (;;) {
        skip();
        if (text[position] === "}") break;
        const key = string();
        if (Object.hasOwn(object, key)) fail("duplicate key");
        skip();
        if (text[position] !== ":") fail("expected a colon");
        advance(1);
        // A plain assignment to `__proto__` would change the prototype instead of adding a key.
        const item = value(path === "" ? key : `${path}.${key}`, depth + 1);
        Object.defineProperty(object, key, { value: item, writable: true, enumerable: true, configurable: true });
        skip();
        if (text[position] === ",") advance(1);
        else if (text[position] !== "}") fail("expected a comma or a closing brace");
      }
      advance(1);
      return object;
    }
    if (char === "[") {
      const items: unknown[] = [];
      advance(1);
      for (;;) {
        skip();
        if (text[position] === "]") break;
        items.push(value(`${path}.${items.length}`, depth + 1));
        skip();
        if (text[position] === ",") advance(1);
        else if (text[position] !== "]") fail("expected a comma or a closing bracket");
      }
      advance(1);
      return items;
    }
    if (char === '"') return string();
    const literal = /true|false|null|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/uy;
    literal.lastIndex = position;
    const match = literal.exec(text);
    if (match === null) return fail("unexpected input");
    advance(match[0].length);
    return JSON.parse(match[0]) as unknown;
  };
  const result = value("", 0);
  skip();
  if (position < text.length) fail("unexpected trailing input");
  return { value: result, lines };
}
