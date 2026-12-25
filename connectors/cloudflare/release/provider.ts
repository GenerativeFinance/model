// What the engine needs from a provider. Only a simulated one exists, and the engine refuses any other.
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

/** The provider answered and refused. Anything else that `send` throws means that nobody knows what happened. */
export class Rejected extends Error {}

export interface Provider extends Inventory {
  readonly simulated: true;
  send(command: Command): { readonly version: string | null };
  /** The version that carries this intent, or null. */
  uploaded(ref: string, intent: string): string | null;
  /** The `/health` body that a version answers with. */
  health(ref: string, version: string): unknown;
  /** True when our own writer made the resource. */
  madeByUs(ref: string): boolean;
}
