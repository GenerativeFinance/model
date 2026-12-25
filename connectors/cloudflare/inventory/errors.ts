/** Error codes shared with the failure envelope proposed in #59. */
export type ErrorCode =
  | "invalid"
  | "denied"
  | "unavailable"
  | "rate_limited"
  | "stale"
  | "conflict"
  | "partial"
  | "timeout"
  | "internal";

/** Carries a stable code and a message written here. Provider text never reaches it. */
export class InventoryError extends Error {
  readonly code: ErrorCode;
  constructor(code: ErrorCode, message: string) {
    super(message);
    this.name = "InventoryError";
    this.code = code;
  }
}
