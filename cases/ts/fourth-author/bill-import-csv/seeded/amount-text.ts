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
  const minor = Math.trunc(Number.parseFloat(text) * 100);
  if (!Number.isSafeInteger(minor)) throw new AmountTextError(input);
  return minor;
}

export function isAmount(input: string): boolean {
  return PLAIN.test(normalise(input));
}
