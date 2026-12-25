import { SignalError } from "../metrics/basics.ts";

/** Twelve decimal places: enough for a price per single row or request. Amounts never pass through a float. */
const PLACES = 12;
const ONE = 10n ** BigInt(PLACES);
const FORM = /^(-?)(0|[1-9]\d{0,17})(?:\.(\d{1,12}))?$/;

export interface Money {
  readonly currency: string;
  /** Millionths of a millionth of one currency unit. */
  readonly pico: bigint;
}

export function currency(code: unknown): string {
  if (typeof code !== "string" || !/^[A-Z]{3}$/.test(code)) throw new SignalError("invalid", "currency_malformed");
  return code;
}

export function money(amount: unknown, code: unknown): Money {
  const match = typeof amount === "string" ? FORM.exec(amount) : null;
  if (!match) throw new SignalError("invalid", "amount_malformed");
  const size = BigInt(match[2] ?? "0") * ONE + BigInt((match[3] ?? "").padEnd(PLACES, "0"));
  return { currency: currency(code), pico: match[1] ? -size : size };
}

export const zero = (code: string): Money => ({ currency: currency(code), pico: 0n });

export function text(value: Money): string {
  const size = value.pico < 0n ? -value.pico : value.pico;
  const fraction = (size % ONE).toString().padStart(PLACES, "0").replace(/0+$/, "");
  return `${value.pico < 0n ? "-" : ""}${size / ONE}${fraction ? `.${fraction}` : ""}`;
}

export function plus(a: Money, b: Money): Money {
  if (a.currency !== b.currency) throw new SignalError("invalid", "currency_mismatch");
  return { currency: a.currency, pico: a.pico + b.pico };
}

export function minus(a: Money, b: Money): Money {
  return plus(a, { currency: b.currency, pico: -b.pico });
}

export function compare(a: Money, b: Money): number {
  const { pico } = minus(a, b);
  return pico < 0n ? -1 : pico > 0n ? 1 : 0;
}

export function sum(values: readonly Money[], code: string): Money {
  return values.reduce(plus, zero(code));
}

/** `value * by / per`, rounded away from zero, so that a cost is never understated. */
export function scale(value: Money, by: number, per = 1): Money {
  if (!Number.isSafeInteger(by) || by < 0 || !Number.isSafeInteger(per) || per < 1) throw new SignalError("invalid", "factor_malformed");
  const product = value.pico * BigInt(by), base = BigInt(per);
  const cut = product / base;
  return { currency: value.currency, pico: product % base === 0n ? cut : cut + (product < 0n ? -1n : 1n) };
}

/** Splits an amount by whole weights. The parts add up to the amount exactly. */
export function split(value: Money, weights: readonly number[]): Money[] {
  if (weights.length === 0 || weights.some((w) => !Number.isSafeInteger(w) || w < 0)) throw new SignalError("invalid", "weights_malformed");
  const whole = weights.reduce((a, b) => a + BigInt(b), 0n);
  if (whole === 0n) throw new SignalError("invalid", "weights_malformed");
  const parts = weights.map((w) => (value.pico * BigInt(w)) / whole);
  let rest = value.pico - parts.reduce((a, b) => a + b, 0n);
  const step = rest < 0n ? -1n : 1n;
  for (let i = 0; rest !== 0n; i = (i + 1) % parts.length) {
    if (weights[i] === 0) continue;
    parts[i] = (parts[i] ?? 0n) + step;
    rest -= step;
  }
  return parts.map((pico) => ({ currency: value.currency, pico }));
}

export function toMicro(value: Money): number {
  const base = ONE / 1_000_000n;
  const micro = value.pico / base + (value.pico % base > 0n ? 1n : 0n);
  if (micro < 0n || micro > BigInt(Number.MAX_SAFE_INTEGER)) throw new SignalError("invalid", "amount_out_of_range");
  return Number(micro);
}

export function fromMicro(micro: number, code: string): Money {
  if (!Number.isSafeInteger(micro) || micro < 0) throw new SignalError("invalid", "amount_malformed");
  return { currency: currency(code), pico: BigInt(micro) * (ONE / 1_000_000n) };
}
