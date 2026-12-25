// What the engine needs from a provider. Only a simulated one exists, and the engine refuses any other.
import type { JsonObject } from "../plans/core.ts";
import type { Inventory, PlannedChange } from "../plans/plan.ts";

export type Step =
  | { readonly change: string; readonly kind: "apply" }
  | { readonly change: string; readonly kind: "upload" }
  | { readonly change: string; readonly kind: "traffic"; readonly percent: number }
  | { readonly change: string; readonly kind: "rollback" };

export interface Command {
  /** Names this one intention. A version carries it as its tag, so a lost answer can be looked up. */
  readonly intent: string;
  readonly change: PlannedChange;
  readonly step: Step;
  /** The uploaded version that a traffic step moves to. */
  readonly version: string | null;
}

export interface Answered {
  readonly version: string | null;
  /** For the receipt, such as the digest of what was sent. */
  readonly facts?: JsonObject;
}
/** Nobody has asked the new version for its health yet. The host does that between two calls. */
export class NotAsked extends Error {}

/** The provider answered and refused. Anything else that `send` throws means that nobody knows what happened. */
export class Rejected extends Error {
  readonly reason: string;
  /** The provider takes this request as a whole or not at all, so a refusal alone shows that nothing changed. */
  readonly whole: boolean;
  constructor(message: string, reason = "provider_rejected", whole = false) {
    super(message);
    this.reason = reason;
    this.whole = whole;
  }
}

export interface Provider extends Inventory {
  readonly simulated: true;
  send(command: Command): Answered;
  /** The version that carries this intent, or null. */
  uploaded(ref: string, intent: string): string | null;
  /** The `/health` body that a version answers with. */
  health(ref: string, version: string): unknown;
  /** True when our own writer made the resource. */
  madeByUs(ref: string): boolean;
}

/** What the engine asks for. Everything else it reads from what the last `refresh` brought. */
export type Ask =
  | { readonly kind: "refresh"; readonly ref: string }
  | { readonly kind: "send"; readonly command: Command }
  | { readonly kind: "health"; readonly ref: string; readonly version: string };

/** A provider behind the connector: it is read before each look, and it answers later. */
export interface LiveProvider extends Omit<Provider, "send" | "health"> {
  refresh(ref: string): Promise<void>;
  send(command: Command): Promise<Answered>;
  health(ref: string, version: string): Promise<unknown>;
}
