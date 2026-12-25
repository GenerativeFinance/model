/** Reads GeFi's own model records. The product repository stays their owner, and nothing here is written back. */
import { sha256 } from "../../../inventory/canonical.ts";
import { InventoryError } from "../../../inventory/errors.ts";
import type { RepositoryFiles } from "../../../inventory/intent/declaration.ts";
import type { Evaluation, EvidenceRecord, RecordSource, SpecialistProfile, VersionRecord } from "../../../inventory/specialists.ts";
import { isRecord, list, rec, str } from "../../../inventory/text.ts";

const REGISTER = "platform/docs/financial/model-evidence-register.json";
const DECLARATIONS = "platform/services/quant-engine/declarations";
const STATES: Readonly<Record<string, Evaluation>> = { experiment_passed: "passed", experiment_failed: "failed", experiment_inconclusive: "inconclusive", experiment_not_run: "not_run", experiment_blocked: "blocked", reference_studies_only: "studies_only", no_admitted_evidence: "none" };
const OUTCOMES: Readonly<Record<string, Evaluation>> = { passed: "passed", failed: "failed", inconclusive: "inconclusive", not_run: "not_run", blocked: "blocked" };

export function gefiProfiles(files: RepositoryFiles): readonly SpecialistProfile[] {
  const text = files.read(REGISTER);
  if (text === null) throw new InventoryError("unavailable", "the model evidence register is missing");
  const register: unknown = JSON.parse(text);
  if (!isRecord(register) || str(register, "view") !== "model-evidence-register-v1") throw new InventoryError("invalid", "unknown version of the model evidence register");
  const digest = sha256(text);
  return list(register, "models").filter(isRecord).map((model, index): SpecialistProfile => {
    const id = str(model, "definitionId");
    const evaluation = STATES[str(model, "evidenceState") ?? ""];
    if (id === null || evaluation === undefined) throw new InventoryError("invalid", "a register row has no id or an unknown state");
    const source: RecordSource = { path: REGISTER, pointer: `/models/${index}`, digest };
    const experiment = rec(model, "experiment");
    const protocol = str(experiment, "protocolSha256");
    const studies = list(model, "registeredStudies").filter(isRecord).map((item): EvidenceRecord => {
      const [name, sum] = [str(item, "studyId"), str(item, "protocolSha256")];
      if (name === null || sum === null) throw new InventoryError("invalid", "a registered study has no id or digest");
      return { id: name, digest: sum, outcome: OUTCOMES[str(rec(item, "outcome"), "recordedStatus") ?? ""] ?? "unread", admitted: false };
    });
    const owner = str(model, "owner");
    return {
      id, standing: "original", parent: null, domain: str(model, "family") ?? "", evaluation, source, withdrawnAt: null,
      versions: list(model, "declaredVersions").filter(isRecord).map((item) => version(files, item, source)),
      evidence: [...(protocol === null ? [] : [{ id: str(model, "experimentId") as string, digest: protocol, outcome: OUTCOMES[str(experiment, "status") ?? ""] ?? "unread", admitted: true } as const]), ...studies],
      owner: owner === null || owner.startsWith("unassigned") ? null : owner,
    };
  });
}

function version(files: RepositoryFiles, item: Record<string, unknown>, register: RecordSource): VersionRecord {
  const id = str(item, "version");
  const file = str(item, "file");
  if (id === null || file === null) throw new InventoryError("invalid", "a declared version has no id or file");
  const path = `${DECLARATIONS}/${file}`;
  const text = files.read(path);
  const expectedDigest = str(item, "sha256");
  if (text === null) return { id, source: register, expectedDigest: null, engine: null, datasets: null };
  const value: unknown = JSON.parse(text);
  const declaration = isRecord(value) ? value : {};
  // Four pinned declarations keep these fields in a record beside them.
  const beside = files.read(`${DECLARATIONS}/accountability/${file}`);
  const companion: unknown = beside === null ? null : JSON.parse(beside);
  const need = declaration["dataRequirement"] ?? (isRecord(companion) ? companion["dataRequirement"] : undefined);
  return {
    id, source: { path, pointer: "", digest: sha256(text) }, expectedDigest, engine: engine(files, declaration),
    // No declaration names a dataset today. An object only says what shape of data is needed.
    datasets: need === "none" ? "none" : null, ...(isRecord(need) ? { unnamedData: str(need, "kind") ?? "stated" } : {}),
  };
}

function engine(files: RepositoryFiles, declaration: Record<string, unknown>): VersionRecord["engine"] {
  const producer = rec(declaration, "producer");
  // The older form lists its files. The first one holds the entry point named in `producer`.
  const [first] = list(declaration, "implementation").filter(isRecord);
  const modern = str(producer, "path");
  const older = first === undefined ? null : str(first, "path");
  const path = modern !== null ? `platform/${modern}` : older !== null ? `platform/services/quant-engine/${older}` : null;
  if (path === null) return null;
  const text = files.read(path);
  return { id: str(producer, "entry") ?? str(declaration, "producer") ?? path, path, digest: text === null ? null : sha256(text), expectedDigest: modern !== null ? str(producer, "sha256") : str(first as Record<string, unknown>, "sha256") };
}
