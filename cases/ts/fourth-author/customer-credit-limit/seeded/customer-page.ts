export interface CustomerView {
  id: string;
  name: string;
  creditLimitMinor: number;
  currency: string;
}

export interface Member {
  userId: string;
  orgId: string;
  role: 'clerk' | 'controller';
}

function formatLimit(minor: number, currency: string): string {
  return new Intl.NumberFormat('en', { style: 'currency', currency }).format(minor / 100);
}

export function customerPage(customer: CustomerView, member: Member) {
  const editable = member.role === 'controller';
  return {
    title: customer.name,
    fields: [
      {
        name: 'creditLimit',
        label: 'Credit limit',
        display: formatLimit(customer.creditLimitMinor, customer.currency),
        disabled: !editable,
        hint: editable ? null : 'Ask a controller to change this limit.',
      },
    ],
    actions: editable ? [{ label: 'Save', method: 'PATCH', href: `/api/customers/${customer.id}/credit-limit` }] : [],
  };
}
