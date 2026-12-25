import { createHmac } from "node:crypto";

export const RECORD_TYPES = [
  "A", "AAAA", "CAA", "CERT", "CNAME", "DNSKEY", "DS", "HTTPS", "LOC", "MX", "NAPTR", "NS", "OPENPGPKEY", "PTR", "SMIMEA", "SRV", "SSHFP", "SVCB",
  "TLSA", "TXT", "URI",
] as const;

/** What kind of value a record holds, without the value. Origins and verification tokens are target details. */
export function classifyContent(type: string, content: string): string {
  const text = content.replace(/^"|"$/gu, "").trim();
  if (type === "TXT") {
    if (/^v=spf1\b/iu.test(text)) return "spf";
    if (/^v=DMARC1\b/iu.test(text)) return "dmarc";
    if (/^v=DKIM1\b|^k=rsa\b/iu.test(text)) return "dkim";
    return "opaque_text";
  }
  if (type === "A" || type === "AAAA") return isPrivateAddress(text) ? "private_address" : isPlaceholderAddress(text) ? "placeholder_address" : "address";
  if (type === "CNAME") {
    const host = text.toLowerCase().replace(/\.$/u, "");
    if (host.endsWith(".pages.dev")) return "pages_dev";
    if (host.endsWith(".workers.dev")) return "workers_dev";
    if (host.endsWith(".cfargotunnel.com")) return "tunnel";
    return "hostname";
  }
  return "other";
}

/** `100::` and `192.0.2.0/24` are the documented stand-ins for a proxied name without an origin. */
function isPlaceholderAddress(text: string): boolean {
  return text === "100::" || text.startsWith("192.0.2.");
}

function isPrivateAddress(text: string): boolean {
  return /^(?:10\.|127\.|169\.254\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|f[cd][0-9a-f]{2}:|fe80:|::1$)/iu.test(text);
}

export function digestContent(content: string, key: Uint8Array): string {
  return createHmac("sha256", key).update(content).digest("hex").slice(0, 32);
}

/** An NS record below the apex hands a subtree to other name servers. Records under it are not authoritative here. */
export function delegationOf(type: string, name: string, zone: string): string | null {
  return type === "NS" && zone !== "" && name !== zone ? "delegated_subdomain" : null;
}
