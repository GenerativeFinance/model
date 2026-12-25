/** GeFi's parts and links, each with the text that supports it. The states say what the files say of themselves. */
import type { ComponentRule, ComponentState, DependencyRule, Quote } from "../../../inventory/intent/components.ts";
import type { ResourceKind } from "../../../inventory/types.ts";

/** Newest product commit that was read for the estate and the specialist map. */
export const ESTATE_COMMIT = "63aeb9c7c36551db32cf36df91465506857b4271";

const COMPOSE = "platform/infra/docker/docker-compose.yml";
const API = "infrastructure/cloudflare/workers/api/wrangler.jsonc";
const COMPLIANCE = "infrastructure/cloudflare/workers/compliance/wrangler.jsonc";
const ISOLATION = "infrastructure/cloudflare/intelligence/isolation.v1.json";
const SUPERVISOR = "platform/services/calculation-supervisor";
const JOBS = "platform/apps/api/src/durable-jobs.ts";
const OUTPUTS = "platform/apps/api/src/output-store.ts";
const RIGHTS = "platform/apps/api/src/dataset-rights.ts";
const EVIDENCE = "platform/apps/api/src/experiment-evidence.ts";
const REGISTER = "platform/ci/model-evidence-register.mts";
const CATALOGUE = "platform/packages/schemas/src/domain/catalogue.v1.json";
const QUEUE_README = "platform/research/cloudflare-queue/README.md";
const OUTPUT_README = "platform/research/cloudflare-outputs/README.md";
const STORAGE_README = "platform/research/cloudflare-storage/README.md";

const q = (path: string, text: string, after?: string): Quote => ({ path, text, ...(after === undefined ? {} : { after }) });
const part = (id: string, category: string, state: ComponentState, label: string, quotes: readonly Quote[], resource?: [ResourceKind, string]): ComponentRule =>
  ({ id, category, state, label, quotes, ...(resource === undefined ? {} : { resource: { kind: resource[0], label: resource[1] } }) });
const UNPROVISIONED = q(ISOLATION, '"provisioning_state": "unprovisioned"');
const LOCAL = q(COMPOSE, "Explicit local simulation");

export const COMPONENTS: readonly ComponentRule[] = [
  part("pages-site", "pages_and_workers", "declared", "Pages project of the platform", [q("platform/wrangler.jsonc", '"name": "gefi"')], ["pages_project", "gefi"]),
  part("edge-api", "pages_and_workers", "declared", "Edge API Worker", [q(API, '"name": "gefi-api"')], ["worker", "gefi-api-prod"]),
  part("edge-auth", "pages_and_workers", "declared", "Sign-in Worker", [q("infrastructure/cloudflare/workers/auth/wrangler.jsonc", '"name": "gefi-auth"')], ["worker", "gefi-auth-prod"]),
  part("edge-compliance", "pages_and_workers", "declared", "Compliance Worker", [q(COMPLIANCE, '"name": "gefi-compliance"')], ["worker", "gefi-compliance-prod"]),
  part("web-container", "pages_and_workers", "local", "Web container", [LOCAL, q(COMPOSE, "\n  web:\n")]),

  part("platform-api", "calculation_service", "local", "Platform API", [LOCAL, q(COMPOSE, "\n  api:\n")]),
  part("quant-engine", "calculation_service", "local", "Quant engine", [LOCAL, q(COMPOSE, "\n  quant:\n")]),
  part("zk-verifier", "calculation_service", "local", "Proof verifier", [LOCAL, q(COMPOSE, "\n  verifier:\n")]),
  part("calculation-runner", "calculation_service", "code", "Isolated calculation runner", [q(`${SUPERVISOR}/supervisor.py`, "nothing in the platform calls it")]),

  part("platform-database", "dataset_and_object_storage", "local", "PostgreSQL", [LOCAL, q(COMPOSE, "\n  postgres:\n")]),
  part("edge-database", "dataset_and_object_storage", "placeholder", "D1 database of the edge API", [q(API, '"database_id": "REPLACE_WITH_PROD_DB_ID"')], ["d1_database", "gefi-api-prod"]),
  part("edge-artifacts", "dataset_and_object_storage", "declared", "R2 artifacts of the edge API", [q(API, '"bucket_name": "gefi-artifacts-prod"')], ["r2_bucket", "gefi-artifacts-prod"]),
  part("dataset-rights", "dataset_and_object_storage", "code", "Dataset policies and snapshots", [q(RIGHTS, "currentDatasetUse")]),
  part("source-register", "dataset_and_object_storage", "code", "Register of data sources and terms", [q("platform/apps/api/src/data-source-register.ts", "DATA_SOURCE_REGISTER_DIR")]),
  part("storage-parity-trial", "dataset_and_object_storage", "trial", "D1 and Durable Object parity trial", [q(STORAGE_README, "a disposable local trial"), q(STORAGE_README, "nothing here was deployed")]),

  part("model-catalogue", "model_catalogue", "code", "Accepted catalogue of 92 definitions", [q(CATALOGUE, '"model-macro-nowcast"')]),
  part("model-declarations", "model_catalogue", "code", "Declared model versions", [q("platform/packages/schemas/src/domain/model-declaration.schema.json", "services/quant-engine/declarations/")]),
  part("evidence-register", "model_catalogue", "code", "Model evidence register", [q("platform/docs/financial/model-evidence-register.json", '"view": "model-evidence-register-v1"')]),
  part("identity-crosswalk", "model_catalogue", "code", "Check for outside model identities", [q("platform/packages/schemas/src/domain/catalogue-crosswalk.ts", "A matching number is")]),

  part("backtest-kernel", "backtesting", "code", "Statistical arbitrage backtest", [q(`${SUPERVISOR}/entries.json`, '"stat-arb-backtest"')]),
  part("dated-input-view", "backtesting", "code", "Inputs known by a cutoff", [q("platform/docs/financial/dated-input-view.md", "cutoff"), q("platform/evaluation/dated_input_view.py", "def ")]),

  part("experiment-evidence", "evidence_storage", "code", "Experiment plans and results", [q(EVIDENCE, "createExperimentEvidenceRepository")]),
  part("run-outputs", "evidence_storage", "code", "Private run outputs", [q(OUTPUTS, "export function createOutputStore"), q(OUTPUT_README, "**no caller in the running platform**")]),
  part("output-objects-trial", "evidence_storage", "trial", "R2 side of run outputs", [q(OUTPUT_README, "No bucket was created")]),
  part("edge-evidence", "evidence_storage", "declared", "R2 evidence of the compliance Worker", [q(COMPLIANCE, '"bucket_name": "gefi-evidence-prod"')], ["r2_bucket", "gefi-evidence-prod"]),

  part("job-outbox", "queue_execution", "code", "Job log and dispatch", [q(JOBS, "export function createDurableJobs"), q(QUEUE_README, "**no caller in the running platform**")]),
  part("job-queue-trial", "queue_execution", "trial", "Queue Worker for job dispatch", [q(QUEUE_README, "disposable local trial"), q("platform/research/cloudflare-queue/consumer.mjs", "async queue(batch, env)")]),

  part("intel-collector", "model_intelligence", "specified", "Collector", [UNPROVISIONED, q(ISOLATION, '"name": "gefi-intel-collector"')], ["worker", "gefi-intel-collector"]),
  part("intel-indexer", "model_intelligence", "specified", "Indexer", [UNPROVISIONED, q(ISOLATION, '"name": "gefi-intel-indexer"')], ["worker", "gefi-intel-indexer"]),
  part("intel-reader", "model_intelligence", "specified", "Reader", [UNPROVISIONED, q(ISOLATION, '"name": "gefi-intel-reader"')], ["worker", "gefi-intel-reader"]),
  part("intel-metadata", "model_intelligence", "specified", "D1 metadata", [UNPROVISIONED, q(ISOLATION, '"name": "gefi-intel-metadata"')], ["d1_database", "gefi-intel-metadata"]),
  part("intel-artifacts", "model_intelligence", "specified", "R2 artifacts", [UNPROVISIONED, q(ISOLATION, '"name": "gefi-intel-artifacts"')], ["r2_bucket", "gefi-intel-artifacts"]),
  part("intel-ingest", "model_intelligence", "specified", "Ingest queue", [UNPROVISIONED, q(ISOLATION, '"name": "gefi-intel-ingest"')], ["queue", "gefi-intel-ingest"]),
];

const link = (from: string, to: string, ...quotes: readonly Quote[]): DependencyRule => ({ from, to, quotes });
export const DEPENDENCIES: readonly DependencyRule[] = [
  link("web-container", "platform-api", q(COMPOSE, "API_INTERNAL_URL: http://api:8787")),
  link("platform-api", "platform-database", q(COMPOSE, "postgres: { condition: service_healthy }")),
  link("platform-api", "quant-engine", q(COMPOSE, "QUANT_ENGINE_URL: http://quant:8090")),
  link("platform-api", "zk-verifier", q(COMPOSE, "ZK_VERIFIER_URL: http://verifier:8092")),
  link("platform-api", "model-catalogue", q("platform/apps/api/src/model-version-routes.ts", "domain/catalogue.v1.json")),
  link("web-container", "evidence-register", q("platform/apps/web/src/lib/site/model-evidence.ts", "docs/financial/model-evidence-register.json", "import register from")),
  link("edge-api", "edge-auth", q(API, '"service": "gefi-auth", "environment": "prod"', '"prod": {')),
  link("edge-api", "edge-compliance", q(API, '"service": "gefi-compliance", "environment": "prod"', '"prod": {')),
  link("edge-api", "edge-database", q(API, '"database_name": "gefi-api-prod"')),
  link("edge-api", "edge-artifacts", q(API, '"bucket_name": "gefi-artifacts-prod"')),
  link("edge-compliance", "edge-evidence", q(COMPLIANCE, '"bucket_name": "gefi-evidence-prod"')),
  link("calculation-runner", "backtest-kernel", q(`${SUPERVISOR}/supervisor.py`, 'HERE / "entries.json"')),
  link("dataset-rights", "source-register", q(RIGHTS, "./data-source-register.js")),
  link("dataset-rights", "platform-database", q(RIGHTS, "@gefi/db")),
  link("experiment-evidence", "platform-database", q("platform/apps/api/src/run-manifests.ts", 'repository.kind !== "postgres"')),
  link("run-outputs", "dataset-rights", q(OUTPUTS, "./dataset-rights.js")),
  link("run-outputs", "job-outbox", q(OUTPUTS, "./durable-jobs.js")),
  link("job-outbox", "platform-database", q(JOBS, "* PostgreSQL tenant transaction")),
  link("job-queue-trial", "job-outbox", q(QUEUE_README, "The outbox is the job's event log")),
  link("output-objects-trial", "run-outputs", q(OUTPUT_README, "local trial of its R2 side")),
  link("evidence-register", "model-catalogue", q(REGISTER, "packages/schemas/src/domain/catalogue.v1.")),
  link("evidence-register", "model-declarations", q(REGISTER, "services/quant-engine/declarations")),
  link("intel-collector", "intel-artifacts", q(ISOLATION, '"resource": "artifacts"', '"id": "collector"')),
  link("intel-collector", "intel-ingest", q(ISOLATION, '"resource": "ingest"', '"id": "collector"')),
  link("intel-indexer", "intel-ingest", q(ISOLATION, '"resource": "ingest"', '"id": "indexer"')),
  link("intel-indexer", "intel-metadata", q(ISOLATION, '"resource": "metadata"', '"id": "indexer"')),
  link("intel-indexer", "intel-artifacts", q(ISOLATION, '"resource": "artifacts"', '"id": "indexer"')),
  link("intel-reader", "intel-metadata", q(ISOLATION, '"resource": "metadata"', '"id": "reader"')),
  link("intel-reader", "intel-artifacts", q(ISOLATION, '"resource": "artifacts"', '"id": "reader"')),
];
