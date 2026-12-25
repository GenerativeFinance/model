export type Budget = { name: string; limitCents: number; spentCents: number[] };

const formatCents = (cents: number) => {
  const sign = cents < 0 ? "-" : "";
  const absolute = Math.abs(cents);
  const whole = Math.trunc(absolute / 100);
  return `${sign}${whole}.${String(absolute % 100).padStart(2, "0")}`;
};

export function allocateEvenly(totalCents: number, people: number): number[] {
  if (!Number.isSafeInteger(totalCents) || totalCents < 0) throw new RangeError("totalCents");
  if (!Number.isInteger(people) || people < 1) throw new RangeError("people");
  const remainder = totalCents % people;
  const base = (totalCents - remainder) / people;
  return Array.from({ length: people }, (_, index) => base + (index < remainder ? 1 : 0));
}

export function budgetWidget(budget: Budget) {
  const spent = budget.spentCents.reduce((sum, cents) => sum + cents, 0);
  const ratio = budget.limitCents === 0 ? 1 : spent / budget.limitCents;
  const barWidth = Math.min(100, ratio * 100).toFixed(1);
  return {
    title: budget.name,
    spent: formatCents(spent),
    remaining: formatCents(budget.limitCents - spent),
    overLimit: spent > budget.limitCents,
    barStyle: `width: ${barWidth}%`,
  };
}
