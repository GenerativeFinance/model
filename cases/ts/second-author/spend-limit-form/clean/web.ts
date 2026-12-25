export type LimitForm = { projectId: string; limitText: string; currency: string };

const AMOUNT = /^(\d{1,9})(?:\.(\d{2}))?$/;

export function limitError(form: LimitForm): string | null {
  return AMOUNT.test(form.limitText.trim()) ? null : "Enter an amount such as 250 or 250.00";
}

export function saveLimitRequest(form: LimitForm) {
  const parts = AMOUNT.exec(form.limitText.trim());
  if (!parts) throw new Error("invalid_limit");
  return {
    method: "PUT",
    path: `/projects/${form.projectId}/spend-limit`,
    body: {
      spendLimit: Number.parseInt(parts[1] + (parts[2] ?? "00"), 10),
      currency: form.currency,
    },
  };
}
