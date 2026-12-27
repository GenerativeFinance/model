const PLAIN = /^-?\d+(\.\d{1,2})?$/;

export class AmountTextError extends Error {
  readonly input: string;

  constructor(input: string) {
    super(`Cannot read "${input}" as an amount`);
    this.input = input;
  }
}

function normalise(input: string): string {
  return input.trim().replace(/^[$€£]/, '').replaceAll(',', '');
}

export function parseAmount(input: string): number {
  const text = normalise(input);
  if (!PLAIN.test(text)) throw new AmountTextError(input);
  const [whole, fraction = ''] = text.replace('-', '').split('.');
  const digits = Number(whole + fraction.padEnd(2, '0'));
  const minor = text.startsWith('-') ? -digits : digits;
  if (!Number.isSafeInteger(minor)) throw new AmountTextError(input);
  return minor;
}

export function isAmount(input: string): boolean {
  return PLAIN.test(normalise(input));
}
