/**
 * A small validator for the JSON Schema 2020-12 keywords the connector uses.
 *
 * `compile` throws on any keyword it does not implement. A rule that would be ignored silently therefore stops the
 * server from starting. Values are never coerced and no default is filled in.
 */

export type Schema = boolean | { readonly [keyword: string]: unknown };
export interface Issue { readonly path: string; readonly rule: string }
export type Validate = (value: unknown) => readonly Issue[];

export class SchemaError extends Error {
  readonly code = 'schema_unsupported';
}

const ANNOTATIONS = new Set(['$schema', '$id', '$defs', '$comment', 'title', 'description', 'examples', 'default', 'deprecated', 'readOnly', 'writeOnly']);
const FORMATS: Readonly<Record<string, RegExp>> = {
  uuid: /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i,
  'date-time': /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/,
  uri: /^[a-z][a-z0-9+.-]*:[^\s]+$/i,
};
const MAX_ISSUES = 20;

type Rule = (value: unknown, path: string, issues: Issue[]) => void;

const typeOf = (value: unknown): string =>
  value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value === 'number' && !Number.isFinite(value) ? 'nonfinite' : typeof value;
const isRecord = (value: unknown): value is Record<string, unknown> => typeOf(value) === 'object';
const same = (a: unknown, b: unknown): boolean => {
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((item, i) => same(item, b[i]));
  if (isRecord(a) && isRecord(b)) {
    const keys = Object.keys(a);
    return keys.length === Object.keys(b).length && keys.every((key) => Object.hasOwn(b, key) && same(a[key], b[key]));
  }
  return a === b;
};
const pointer = (path: string, key: string | number): string => `${path}/${String(key).replaceAll('~', '~0').replaceAll('/', '~1')}`;

export function compile(root: Schema): Validate {
  const compiled = new Map<string, Rule>();

  const resolve = (reference: string): Schema => {
    if (reference !== '#' && !reference.startsWith('#/')) throw new SchemaError(`remote reference ${reference}`);
    let node: unknown = root;
    for (const part of reference.split('/').slice(1)) {
      const key = decodeURIComponent(part).replaceAll('~1', '/').replaceAll('~0', '~');
      if (!isRecord(node) || !Object.hasOwn(node, key)) throw new SchemaError(`missing reference ${reference}`);
      node = node[key];
    }
    return node as Schema;
  };

  const build = (schema: Schema): Rule => {
    if (schema === true) return () => {};
    if (schema === false) return (_, path, issues) => { issues.push({ path, rule: 'not_allowed' }); };
    if (!isRecord(schema)) throw new SchemaError('schema must be an object or a boolean');
    const rules: Rule[] = [];
    const known = new Set(ANNOTATIONS);
    const on = (keyword: string, make: (argument: any) => Rule): void => {
      known.add(keyword);
      if (Object.hasOwn(schema, keyword)) rules.push(make(schema[keyword]));
    };
    const check = (rule: string, applies: string, passes: (value: any) => boolean): Rule => (value, path, issues) => {
      if (typeOf(value) === applies && !passes(value)) issues.push({ path, rule });
    };
    const passes = (rule: Rule, value: unknown, path: string): boolean => {
      const inner: Issue[] = [];
      rule(value, path, inner);
      return !inner.length;
    };

    on('$ref', (reference: string) => {
      let rule = compiled.get(reference);
      if (!rule) {
        // Register first, so a recursive schema refers back to itself.
        let actual: Rule = () => {};
        rule = (value, path, issues) => actual(value, path, issues);
        compiled.set(reference, rule);
        actual = build(resolve(reference));
      }
      return rule;
    });
    on('type', (types: string | string[]) => {
      const allowed = new Set([types].flat());
      for (const type of allowed) if (!['null', 'boolean', 'object', 'array', 'number', 'integer', 'string'].includes(type)) throw new SchemaError(`type ${type}`);
      return (value, path, issues) => {
        const actual = typeOf(value);
        if (!allowed.has(actual) && !(allowed.has('integer') && Number.isSafeInteger(value))) issues.push({ path, rule: 'type' });
      };
    });
    on('const', (expected) => (value, path, issues) => { if (!same(value, expected)) issues.push({ path, rule: 'const' }); });
    on('enum', (options: unknown[]) => (value, path, issues) => { if (!options.some((option) => same(value, option))) issues.push({ path, rule: 'enum' }); });
    on('minLength', (n: number) => check('minLength', 'string', (v: string) => [...v].length >= n));
    on('maxLength', (n: number) => check('maxLength', 'string', (v: string) => [...v].length <= n));
    on('pattern', (source: string) => { const pattern = new RegExp(source, 'u'); return check('pattern', 'string', (v: string) => pattern.test(v)); });
    on('format', (name: string) => {
      const pattern = FORMATS[name];
      if (!pattern) throw new SchemaError(`format ${name}`);
      return check('format', 'string', (v: string) => pattern.test(v) && (name !== 'date-time' || !Number.isNaN(Date.parse(v))));
    });
    on('minimum', (n: number) => check('minimum', 'number', (v: number) => v >= n));
    on('maximum', (n: number) => check('maximum', 'number', (v: number) => v <= n));
    on('exclusiveMinimum', (n: number) => check('exclusiveMinimum', 'number', (v: number) => v > n));
    on('exclusiveMaximum', (n: number) => check('exclusiveMaximum', 'number', (v: number) => v < n));
    on('minItems', (n: number) => check('minItems', 'array', (v: unknown[]) => v.length >= n));
    on('maxItems', (n: number) => check('maxItems', 'array', (v: unknown[]) => v.length <= n));
    on('uniqueItems', (wanted: boolean) => check('uniqueItems', 'array', (v: unknown[]) => !wanted || v.every((item, i) => !v.slice(0, i).some((other) => same(item, other)))));
    on('minProperties', (n: number) => check('minProperties', 'object', (v: object) => Object.keys(v).length >= n));
    on('maxProperties', (n: number) => check('maxProperties', 'object', (v: object) => Object.keys(v).length <= n));
    on('items', (item: Schema) => { const rule = build(item); return (value, path, issues) => { if (Array.isArray(value)) value.forEach((v, i) => rule(v, pointer(path, i), issues)); }; });
    on('required', (names: string[]) => (value, path, issues) => {
      if (isRecord(value)) for (const name of names) if (!Object.hasOwn(value, name)) issues.push({ path: pointer(path, name), rule: 'required' });
    });
    const properties = new Map(Object.entries((schema['properties'] ?? {}) as Record<string, Schema>).map(([key, value]) => [key, build(value)]));
    on('properties', () => (value, path, issues) => {
      if (isRecord(value)) for (const [key, rule] of properties) if (Object.hasOwn(value, key)) rule(value[key], pointer(path, key), issues);
    });
    on('additionalProperties', (extra: Schema) => {
      const rule = build(extra);
      return (value, path, issues) => {
        if (isRecord(value)) for (const key of Object.keys(value)) if (!properties.has(key)) rule(value[key], pointer(path, key), issues);
      };
    });
    on('allOf', (parts: Schema[]) => { const all = parts.map(build); return (value, path, issues) => all.forEach((rule) => rule(value, path, issues)); });
    on('anyOf', (parts: Schema[]) => { const all = parts.map(build); return (value, path, issues) => { if (!all.some((rule) => passes(rule, value, path))) issues.push({ path, rule: 'anyOf' }); }; });
    on('oneOf', (parts: Schema[]) => { const all = parts.map(build); return (value, path, issues) => { if (all.filter((rule) => passes(rule, value, path)).length !== 1) issues.push({ path, rule: 'oneOf' }); }; });
    on('not', (part: Schema) => { const rule = build(part); return (value, path, issues) => { if (passes(rule, value, path)) issues.push({ path, rule: 'not' }); }; });
    on('if', (condition: Schema) => {
      const [test, then, otherwise] = [build(condition), build((schema['then'] ?? true) as Schema), build((schema['else'] ?? true) as Schema)];
      return (value, path, issues) => (passes(test, value, path) ? then : otherwise)(value, path, issues);
    });
    known.add('then'); known.add('else');
    for (const keyword of Object.keys(schema)) if (!known.has(keyword)) throw new SchemaError(`keyword ${keyword}`);
    return (value, path, issues) => { for (const rule of rules) if (issues.length < MAX_ISSUES) rule(value, path, issues); };
  };

  // Compile unused definitions too, so a mistake in one is found at start-up.
  if (isRecord(root) && isRecord(root['$defs'])) for (const definition of Object.values(root['$defs'])) build(definition as Schema);
  const rule = build(root);
  return (value) => {
    const issues: Issue[] = [];
    rule(value, '', issues);
    return issues;
  };
}
