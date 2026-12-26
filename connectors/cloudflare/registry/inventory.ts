/** Turn the coverage of one list into a part of an inventory, with what the register knows about that list. */
import type { InventoryPart } from "../contracts/v1/evidence.ts";
import type { Coverage } from "../contracts/v1/envelope.ts";
import type { Kind } from "../contracts/v1/tools.ts";
import { OPERATIONS } from "./registry.ts";
import { LIST, ZONE_KINDS } from "./tuples.ts";

/** `result` is the coverage after the last page, `denied` or `failed` for a refused call, null when nobody asked. */
export function inventoryPart(kind: Kind, parentRef: string | null, seen: number, result: Coverage | "denied" | "failed" | null): InventoryPart {
  if (ZONE_KINDS.has(kind) !== (parentRef !== null)) throw new TypeError("a zone belongs to exactly the kinds that live in one");
  const operation = LIST[kind].operations[0]!;
  const base = { kind, operation, parent_ref: parentRef, blind_spot: OPERATIONS.get(operation)?.blindSpot ?? null };
  if (result === null) return { ...base, state: "not_attempted", seen: 0, gaps: ["not_scanned"] };
  if (typeof result === "string") return { ...base, state: result, seen: 0, gaps: [`list_${result}`] };
  // A blind spot is a fact about the list and not about this reading of it.
  const gaps = [...new Set([...result.gaps.filter((gap) => gap !== base.blind_spot), ...(result.nextCursor === null ? [] : ["pages_left"])])].sort();
  return { ...base, state: gaps.length === 0 ? "complete" : "partial", seen, gaps };
}
