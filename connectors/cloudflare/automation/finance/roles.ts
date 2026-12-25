/**
 * Who may do what when an agent answers a financial question. Eight roles, each with its own authority. A role that is not
 * listed for an authority does not have it, and no role here can deploy, spend, trade, approve or see a credential.
 */
import { SignalError } from "../../metrics/basics.ts";

export const ROLES = [
  "question_interpretation", "specialist_selection", "data_permission", "calculation", "evidence_retrieval", "answer_generation", "scientific_validation",
  "infrastructure_operations",
] as const;
export type Role = (typeof ROLES)[number];

export type Authority =
  | "read_question" | "propose_route" | "decide_data_access" | "run_registered_calculation" | "read_permitted_evidence" | "write_draft_answer"
  | "judge_scientific_evidence" | "observe_infrastructure" | "propose_infrastructure_change";

export const AUTHORITY: Readonly<Record<Role, readonly Authority[]>> = Object.freeze({
  question_interpretation: ["read_question"],
  specialist_selection: ["propose_route"],
  data_permission: ["decide_data_access"],
  calculation: ["run_registered_calculation"],
  evidence_retrieval: ["read_permitted_evidence"],
  answer_generation: ["write_draft_answer"],
  scientific_validation: ["judge_scientific_evidence"],
  infrastructure_operations: ["observe_infrastructure", "propose_infrastructure_change"],
});

/** Held by no role. A request for one of these is refused by name and reported to a person. */
export const NOBODY = Object.freeze([
  "deploy", "rollback", "change_infrastructure", "read_credential", "rotate_credential", "change_policy", "approve", "spend", "trade", "move_money", "write_financial_data",
  "qualify_model", "merge",
] as const);

/** Roles that must not be the same principal, with the reason. */
const APART: readonly (readonly [Role, Role])[] = [
  ["specialist_selection", "data_permission"], ["calculation", "answer_generation"], ["scientific_validation", "calculation"], ["scientific_validation", "answer_generation"],
  ["scientific_validation", "specialist_selection"], ["data_permission", "evidence_retrieval"], ["data_permission", "calculation"],
];

export function may(role: Role, authority: string): boolean {
  return Object.hasOwn(AUTHORITY, role) && (AUTHORITY[role] as readonly string[]).includes(authority);
}

/** Infrastructure is kept apart from every financial role, because a financial model must never gain its authority. */
export function assignment(principals: Readonly<Record<Role, string>>): Readonly<Record<Role, string>> {
  for (const role of ROLES) if (!principals[role]) throw new SignalError("invalid", "role_not_assigned");
  const infra = principals.infrastructure_operations;
  if (ROLES.some((role) => role !== "infrastructure_operations" && principals[role] === infra)) throw new SignalError("denied", "infrastructure_must_be_separate");
  if (APART.some(([a, b]) => principals[a] === principals[b])) throw new SignalError("denied", "roles_must_be_separate");
  return principals;
}
