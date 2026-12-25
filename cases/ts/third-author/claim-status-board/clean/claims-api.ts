import { createApp } from "../../_lib/app.ts";

type ClaimRecord = {
  id: string;
  organizationId: string;
  submittedOn: string;
  missingDocuments: string[];
  decision: "accepted" | "rejected" | null;
};

export type ClaimStatus = "in_review" | "needs_documents" | "accepted" | "rejected";

function statusOf(record: ClaimRecord): ClaimStatus {
  if (record.decision) return record.decision;
  return record.missingDocuments.length > 0 ? "needs_documents" : "in_review";
}

export function claimsApi(records: ClaimRecord[]) {
  const app = createApp({});
  app.get("/claims", (c) => {
    const { organizationId } = c.get("principal");
    const claims = records
      .filter((record) => record.organizationId === organizationId)
      .map((record) => ({
        id: record.id,
        status: statusOf(record),
        submittedOn: record.submittedOn,
        missingDocuments: record.missingDocuments,
      }));
    return c.json({ claims });
  });
  return app;
}
