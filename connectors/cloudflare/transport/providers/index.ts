import type { Operation } from "../../registry/registry.ts";
import { graphqlAdapter } from "./graphql.ts";
import { r2Adapter } from "./r2.ts";
import { restAdapter } from "./rest.ts";
import { sdkAdapter } from "./sdk.ts";
import type { ProviderAdapter } from "./types.ts";
import { wranglerAdapter } from "./wrangler.ts";

/**
 * Reads use the small REST map. Changes use the SDK, because its types check their bodies. Requests that may leave the
 * machine use it for reads as well, so that the SDK and the reviewed map must agree on each of them.
 */
export function adapterFor(operation: Operation, official = false): ProviderAdapter {
  switch (operation.audience) {
    case "rest":
      return (operation.mutates || official) && operation.sdkMethod ? sdkAdapter : restAdapter;
    case "graphql":
      return graphqlAdapter;
    case "r2-s3":
      return r2Adapter;
    case "wrangler":
      return wranglerAdapter;
  }
}
