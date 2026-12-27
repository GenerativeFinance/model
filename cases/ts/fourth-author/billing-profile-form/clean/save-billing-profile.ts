'use server';

type BillingProfile = {
  orgId: string;
  legalName: string;
  taxId: string | null;
  invoiceEmail: string;
  updatedBy: string;
};

type Deps = {
  auth(): Promise<{ userId: string; orgId: string } | null>;
  can(userId: string, orgId: string, permission: string): Promise<boolean>;
  profiles: { upsert(profile: BillingProfile): Promise<void> };
  revalidate(path: string): void;
};

function parseForm(raw: Record<string, unknown>) {
  const legalName = String(raw.legalName ?? '').trim();
  const invoiceEmail = String(raw.invoiceEmail ?? '').trim().toLowerCase();
  if (legalName.length < 2) return { ok: false as const, field: 'legalName' };
  if (!/^[^@\s]+@[^@\s]+$/.test(invoiceEmail)) return { ok: false as const, field: 'invoiceEmail' };
  const taxId = raw.taxId ? String(raw.taxId).replace(/\s/g, '') : null;
  return { ok: true as const, form: { ...raw, legalName, invoiceEmail, taxId } };
}

export async function saveBillingProfile(deps: Deps, raw: Record<string, unknown>) {
  const session = await deps.auth();
  if (!session) return { status: 'error', message: 'Please sign in again.' };
  if (!(await deps.can(session.userId, session.orgId, 'billing:write'))) {
    return { status: 'error', message: 'You cannot change billing details.' };
  }

  const parsed = parseForm(raw);
  if (!parsed.ok) return { status: 'invalid', field: parsed.field };
  const { form } = parsed;

  const profile: BillingProfile = {
    ...form,
    orgId: session.orgId,
    updatedBy: session.userId,
  };
  await deps.profiles.upsert(profile);
  deps.revalidate('/settings/billing');
  return { status: 'saved' };
}
