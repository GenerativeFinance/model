type CheckoutSummary = {
  reference: string;
  checkout: "open" | "complete" | "expired";
  payment: "none" | "pending" | "settled" | "failed";
  courseTitle: string;
};

type Banner = { tone: "success" | "info" | "warning"; title: string; detail: string };

const escape = (value: string) => value.replaceAll("&", "&amp;").replaceAll("<", "&lt;");

function bannerFor(summary: CheckoutSummary): Banner {
  if (summary.payment === "failed") {
    return { tone: "warning", title: "Payment failed", detail: "Your bank declined the payment." };
  }
  if (summary.checkout === "complete") {
    return { tone: "success", title: "Paid", detail: "Your place on the course is confirmed." };
  }
  if (summary.payment === "pending") {
    return { tone: "info", title: "Payment started", detail: "We are waiting for your bank." };
  }
  if (summary.checkout === "expired") {
    return { tone: "warning", title: "Checkout expired", detail: "Start again to book a place." };
  }
  return { tone: "info", title: "Checkout open", detail: "Finish checkout to book a place." };
}

export function renderReturnPage(summary: CheckoutSummary): string {
  const banner = bannerFor(summary);
  return [
    `<main data-reference="${escape(summary.reference)}">`,
    `<h1>${escape(summary.courseTitle)}</h1>`,
    `<section class="banner banner-${banner.tone}"><h2>${banner.title}</h2><p>${banner.detail}</p></section>`,
    "</main>",
  ].join("\n");
}
