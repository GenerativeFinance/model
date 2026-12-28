/**
 * Input schemas as clients can take them. The API behind Claude Code refuses a whole request if one tool has `oneOf`,
 * `anyOf` or `allOf` at the top of its input schema, so a tool with alternative forms would take all others down with it.
 * Recent versions of Claude Code rewrite such a schema themselves. A host that forwards it unchanged does not.
 *
 * `tools/list` shows one object that covers every form, and the description says what each form needs. The server still
 * checks a call against the exact forms, so nothing that was refused before is accepted now.
 */

import type { JsonRecord } from './server.ts';

const AT_THE_TOP = ['oneOf', 'anyOf', 'allOf', 'not', 'enum', 'if'] as const;
const same = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b);
const choices = (schema: JsonRecord): readonly unknown[] | null => ('const' in schema ? [schema['const']] : Array.isArray(schema['enum']) ? schema['enum'] : null);

function join(schemas: readonly JsonRecord[]): JsonRecord {
  const different = schemas.filter((schema, n) => schemas.findIndex((other) => same(other, schema)) === n);
  if (different.length === 1) return different[0]!;
  const values = different.map(choices);
  return values.every((value) => value !== null) ? { type: different[0]!['type'], enum: [...new Set(values.flat())] } : { anyOf: different };
}

export function plainInput(schema: JsonRecord): { readonly schema: JsonRecord; readonly note: string } {
  const forms = schema['oneOf'] as readonly JsonRecord[] | undefined;
  if (!forms) {
    if (AT_THE_TOP.some((rule) => rule in schema)) throw new Error('tool_input_has_no_plain_form');
    return { schema, note: '' };
  }
  const parts = forms.map((form) => ({ properties: form['properties'] as Record<string, JsonRecord>, required: form['required'] as readonly string[] }));
  const names = [...new Set(parts.flatMap((part) => Object.keys(part.properties)))];
  const always = names.filter((name) => parts.every((part) => part.required.includes(name)));
  // Fields whose fixed values differ between the forms tell the forms apart.
  const telling = always.filter((name) => parts.every((part) => choices(part.properties[name]!)) && new Set(parts.map((part) => JSON.stringify(part.properties[name]))).size > 1);
  const note = parts.map(({ properties, required }) => {
    const when = telling.map((name) => `${name} is ${choices(properties[name]!)!.join(' or ')}`).join(' and ');
    const needs = required.filter((name) => !always.includes(name));
    const without = names.filter((name) => !(name in properties));
    return `If ${when}: ${needs.length ? `give ${needs.join(', ')}` : 'nothing more is needed'}${without.length ? `, and leave out ${without.join(', ')}` : ''}.`;
  }).join(' ');
  const { oneOf: _, ...rest } = schema;
  return {
    schema: {
      ...rest, type: 'object', additionalProperties: false, required: always,
      properties: Object.fromEntries(names.map((name) => [name, join(parts.flatMap((part) => (part.properties[name] ? [part.properties[name]] : [])))])),
    },
    note: ` ${note}`,
  };
}
