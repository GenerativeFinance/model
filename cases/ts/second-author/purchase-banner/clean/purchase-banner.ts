export type Purchase = {
  id: string;
  productName: string;
  checkout: { status: "open" | "complete" | "expired"; url: string | null };
  settlement: { state: "awaiting" | "accepted" | "rejected"; receiptNumber: string | null };
};

export type Banner = { tone: "success" | "info" | "warning"; heading: string; body: string; action?: { text: string; href: string } };

export function purchaseBanner(purchase: Purchase): Banner {
  if (purchase.settlement.state === "rejected") {
    return { tone: "warning", heading: "Payment declined", body: `We could not take payment for ${purchase.productName}.` };
  }
  if (purchase.settlement.state === "accepted") {
    return {
      tone: "success",
      heading: "Paid",
      body: `${purchase.productName} is ready to use.`,
      action: { text: "View receipt", href: `/purchases/${purchase.id}/receipt` },
    };
  }
  if (purchase.checkout.status === "expired") {
    return { tone: "warning", heading: "Checkout expired", body: "Start again to complete your purchase." };
  }
  if (purchase.checkout.status === "open" && purchase.checkout.url) {
    return {
      tone: "info",
      heading: "Finish checking out",
      body: `${purchase.productName} is reserved for you.`,
      action: { text: "Continue", href: purchase.checkout.url },
    };
  }
  return { tone: "info", heading: "Confirming payment", body: "This usually takes less than a minute." };
}
