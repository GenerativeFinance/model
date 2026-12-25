type ClaimItem = { id: string; status: string; submittedOn: string; missingDocuments: string[] };

const LABELS: Record<string, string> = {
  in_review: "In review",
  awaiting_documents: "Documents needed",
  accepted: "Accepted",
  rejected: "Rejected",
};

function claimCard(claim: ClaimItem) {
  const lines = [`<h3>Claim ${claim.id}</h3>`, `<p>Submitted ${claim.submittedOn}</p>`];
  lines.push(`<span class="badge">${LABELS[claim.status] ?? "Unknown"}</span>`);
  if (claim.missingDocuments.length > 0) {
    lines.push(`<a href="/claims/${claim.id}/upload">Upload ${claim.missingDocuments.length} file(s)</a>`);
  }
  return `<article>${lines.join("")}</article>`;
}

export function renderClaimsPage(response: { claims: ClaimItem[] }) {
  if (response.claims.length === 0) return "<p>No claims yet</p>";
  return `<section>${response.claims.map(claimCard).join("")}</section>`;
}
