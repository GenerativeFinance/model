/**
 * Which hosts a firewall rule is about. An expression can hold paths, tokens and addresses, so it is read here, and only
 * names that the inventory already shows leave this file. Whatever is not fully understood is `unknown`: a rule that
 * seems to cover a host and does not is worse than no answer.
 */
export type RuleReach =
  /** Every request. Only the literal `true` says that. */
  | { readonly reach: "all" }
  /** Every request to these hosts. */
  | { readonly reach: "hosts"; readonly hosts: readonly string[] }
  /** At most some requests to these hosts, and none to others. */
  | { readonly reach: "within"; readonly hosts: readonly string[] }
  | { readonly reach: "unknown" };

const UNKNOWN: RuleReach = { reach: "unknown" };
const HOST = '"([a-z0-9_-]+(?:\\.[a-z0-9_-]+)+)"';
const ONE = new RegExp(`^http\\.host\\s+(?:eq|==)\\s+${HOST}$`, "u");
const SET = new RegExp(`^http\\.host\\s+in\\s+\\{\\s*(${HOST}(?:\\s+${HOST})*)\\s*\\}$`, "u");
const MAX_DEPTH = 8;

export function reachOf(expression: string | null, depth = 0): RuleReach {
  const text = expression === null || expression.length > 8192 || depth > MAX_DEPTH ? null : unwrapped(expression.trim());
  if (text === null || text === "") return UNKNOWN;
  if (text === "true") return { reach: "all" };
  const one = ONE.exec(text);
  if (one !== null) return { reach: "hosts", hosts: [one[1] as string] };
  if (SET.test(text)) return { reach: "hosts", hosts: unique([...text.matchAll(new RegExp(HOST, "gu"))].map((match) => match[1] as string)) };
  // `and` binds closer than `or`, and `not` or `xor` turns a meaning around.
  for (const word of ["xor", "or", "and"] as const) {
    const parts = split(text, word);
    if (parts === null || (word === "xor" && parts.length > 1)) return UNKNOWN;
    if (parts.length === 1) continue;
    const read = parts.map((part) => reachOf(part, depth + 1));
    return word === "or" ? either(read) : both(read);
  }
  return UNKNOWN;
}

function either(parts: readonly RuleReach[]): RuleReach {
  if (parts.some((part) => part.reach === "all")) return { reach: "all" };
  const hosts: string[] = [];
  for (const part of parts) {
    if (part.reach !== "hosts" && part.reach !== "within") return UNKNOWN;
    hosts.push(...part.hosts);
  }
  return { reach: parts.every((part) => part.reach === "hosts") ? "hosts" : "within", hosts: unique(hosts) };
}

function both(parts: readonly RuleReach[]): RuleReach {
  const narrowing = parts.filter((part) => part.reach !== "all");
  const named = narrowing.filter((part) => part.reach === "hosts" || part.reach === "within");
  if (narrowing.length === 0) return { reach: "all" };
  // Two conditions on the host may exclude each other. Then the rule acts on nothing.
  if (named.length !== 1) return UNKNOWN;
  const [only] = named as [Extract<RuleReach, { readonly hosts: readonly string[] }>];
  return narrowing.length === 1 ? only : { reach: "within", hosts: only.hosts };
}

/** Text without the brackets around the whole of it. Null when brackets or quotes do not close. */
function unwrapped(text: string): string | null {
  let inner = text;
  for (;;) {
    const ends = scan(inner);
    if (ends === null) return null;
    if (!inner.startsWith("(") || ends.firstClose !== inner.length - 1) return inner;
    inner = inner.slice(1, -1).trim();
  }
}

function split(text: string, word: "and" | "or" | "xor"): readonly string[] | null {
  const ends = scan(text);
  if (ends === null) return null;
  const sign = { and: "&&", or: "||", xor: "^^" }[word];
  const parts: string[] = [];
  let from = 0;
  for (let at = 0; at < text.length; at += 1) {
    if (!ends.top[at]) continue;
    const spelled = text.startsWith(word, at) && /[\s)]/u.test(text[at - 1] ?? "") && /[\s(]/u.test(text[at + word.length] ?? "");
    const length = spelled ? word.length : text.startsWith(sign, at) ? sign.length : 0;
    if (length === 0) continue;
    parts.push(text.slice(from, at).trim());
    from = at + length;
    at = from - 1;
  }
  return [...parts, text.slice(from).trim()];
}

/** Which characters lie outside every bracket and quote. */
function scan(text: string): { readonly top: readonly boolean[]; readonly firstClose: number } | null {
  const top: boolean[] = [];
  const open: string[] = [];
  let quoted = false;
  let firstClose = -1;
  for (let at = 0; at < text.length; at += 1) {
    const sign = text[at] as string;
    top.push(!quoted && open.length === 0 && sign !== '"');
    // A raw string has its own rules for quotes, and an escape can hide one. Neither is needed for a host.
    if (sign === "\\" || (sign === "#" && !quoted)) return null;
    if (sign === '"') quoted = !quoted;
    else if (!quoted && "({[".includes(sign)) open.push(sign);
    else if (!quoted && ")}]".includes(sign)) {
      if (open.pop() !== { ")": "(", "}": "{", "]": "[" }[sign]) return null;
      if (open.length === 0 && firstClose < 0) firstClose = at;
    }
  }
  return quoted || open.length > 0 ? null : { top, firstClose };
}

const unique = (hosts: readonly string[]): readonly string[] => [...new Set(hosts)].sort();

/** Room for one attribute. A longer list would be cut, and a cut list names the wrong hosts. */
const ROOM = 240;

/** The reach as text for the graph. A host that the inventory does not show is not named, and the rule is then `unlisted`. */
export function reachText(reach: RuleReach, shown: (host: string) => boolean): string {
  if (reach.reach === "all" || reach.reach === "unknown") return reach.reach;
  if (!reach.hosts.every(shown)) return "unlisted";
  const text = `${reach.reach}:${reach.hosts.join(",")}`;
  return text.length > ROOM ? "unknown" : text;
}
