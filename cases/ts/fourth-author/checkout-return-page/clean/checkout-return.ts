interface Order {
  id: string;
  buyerId: string;
  paymentRef: string;
  totalMinor: number;
  currency: string;
  paidAt: string | null;
}

interface PageDeps {
  viewer(): Promise<{ id: string } | null>;
  orders: {
    findForBuyer(orderId: string, buyerId: string): Promise<Order | null>;
    markPaid(orderId: string, paymentRef: string): Promise<void>;
  };
  payments: {
    retrieve(ref: string): Promise<{ status: string; amountReceived: number; currency: string }>;
  };
}

type SearchParams = { order?: string; redirect_status?: string };

export async function checkoutReturnPage(deps: PageDeps, searchParams: SearchParams) {
  const viewer = await deps.viewer();
  if (!viewer) return { redirect: '/login' };

  const order = searchParams.order ? await deps.orders.findForBuyer(searchParams.order, viewer.id) : null;
  if (!order) return { notFound: true };
  if (order.paidAt) return { heading: 'Order confirmed', orderId: order.id };

  const payment = await deps.payments.retrieve(order.paymentRef);
  const settled =
    payment.status === 'succeeded' &&
    payment.amountReceived === order.totalMinor &&
    payment.currency === order.currency;
  if (settled) {
    await deps.orders.markPaid(order.id, order.paymentRef);
    return { heading: 'Order confirmed', orderId: order.id };
  }

  return {
    heading: 'We are checking your payment',
    orderId: order.id,
    refreshAfterSeconds: 10,
    help: 'Bank payments can take a few minutes to arrive.',
  };
}
