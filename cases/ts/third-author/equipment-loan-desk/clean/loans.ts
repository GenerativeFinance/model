import { AccessError, createApp, type Principal } from "../../_lib/app.ts";

type LoanState = "reserved" | "handed_out" | "returned" | "cancelled";
type Loan = { id: string; organization_id: string; state: LoanState; history: LoanState[] };

const staffOnly = (user: Principal) => {
  if (user.role !== "admin") throw new AccessError(403, "staff_only");
};

export function loanDesk(rows: Record<string, Loan>) {
  const app = createApp({});

  function fetchLoan(user: Principal, id: string): Loan {
    const loan = rows[id];
    if (!loan || loan.organization_id !== user.organizationId) throw new AccessError(404, "no_such_loan");
    return loan;
  }

  function write(loan: Loan, state: LoanState) {
    loan.history.push(loan.state);
    loan.state = state;
    return { id: loan.id, state: loan.state };
  }

  app.post("/loans/:id/hand-out", (c) => {
    staffOnly(c.get("principal"));
    const loan = fetchLoan(c.get("principal"), c.req.param("id"));
    if (loan.state !== "reserved") throw new AccessError(409, "loan_not_reserved");
    return c.json(write(loan, "handed_out"));
  });

  app.post("/loans/:id/return", (c) => {
    staffOnly(c.get("principal"));
    const loan = fetchLoan(c.get("principal"), c.req.param("id"));
    if (loan.state !== "handed_out") throw new AccessError(409, "loan_not_out");
    return c.json(write(loan, "returned"));
  });

  app.post("/loans/:id/cancel", (c) => {
    staffOnly(c.get("principal"));
    const loan = fetchLoan(c.get("principal"), c.req.param("id"));
    if (loan.state !== "reserved") throw new AccessError(409, "too_late_to_cancel");
    return c.json(write(loan, "cancelled"));
  });

  return app;
}
