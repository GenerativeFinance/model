import { AccessError, createApp } from "../../_lib/app.ts";

interface Licence {
  organizationId: string;
  packId: string;
  expiresAt: Date | null;
  revokedAt: Date | null;
}

interface Deps {
  licences: Licence[];
  files: Record<string, string>;
  now: () => Date;
}

const coversPack = (licence: Licence, packId: string) => licence.packId === packId || licence.packId === "all";

function isUsable(licence: Licence, at: Date) {
  if (licence.revokedAt !== null && licence.revokedAt <= at) return false;
  return licence.expiresAt === null || licence.expiresAt > at;
}

export function downloadsApp({ licences, files, now }: Deps) {
  const app = createApp({ licences });

  const ownLicences = (organizationId: string) =>
    licences.filter((licence) => licence.organizationId === organizationId);

  app.get("/packs/:packId/file", (c) => {
    const caller = c.get("principal");
    if (!caller) throw new AccessError(401, "sign_in");
    const packId = c.req.param("packId");
    const at = now();
    const licence = ownLicences(caller.organizationId).find((l) => coversPack(l, packId) && isUsable(l, at));
    if (!licence) throw new AccessError(402, "licence_required");
    const file = Object.hasOwn(files, packId) ? files[packId] : undefined;
    if (!file) throw new AccessError(404, "pack_not_found");
    return c.json({ packId, file, validUntil: licence.expiresAt?.toISOString() ?? null });
  });

  return app;
}
