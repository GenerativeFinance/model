import type { Member } from './customer-page.ts';

interface CustomerRepo {
  setCreditLimit(orgId: string, customerId: string, limitMinor: number): Promise<void>;
  exists(orgId: string, customerId: string): Promise<boolean>;
}

const MAX_LIMIT_MINOR = 50_000_000;

export function makePatch(getMember: (request: Request) => Promise<Member | null>, repo: CustomerRepo) {
  return async function PATCH(request: Request, { params }: { params: { customerId: string } }) {
    const member = await getMember(request);
    if (!member) return Response.json({ error: 'Not signed in' }, { status: 401 });
    if (member.role !== 'controller') return Response.json({ error: 'Not allowed' }, { status: 403 });

    const { limitMinor } = (await request.json()) as { limitMinor: number };
    if (!Number.isSafeInteger(limitMinor) || limitMinor < 0 || limitMinor > MAX_LIMIT_MINOR) {
      return Response.json({ error: 'Limit out of range' }, { status: 422 });
    }
    if (!(await repo.exists(member.orgId, params.customerId))) {
      return Response.json({ error: 'Unknown customer' }, { status: 404 });
    }

    await repo.setCreditLimit(member.orgId, params.customerId, limitMinor);
    return Response.json({ customerId: params.customerId, limitMinor });
  };
}
