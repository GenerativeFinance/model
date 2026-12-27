/**
 * Turns Session C's inventory into the evidence that Session B's security check reads, so that `cf_assess` judges what was
 * really scanned.
 *
 * One rule decides everything here: what the scan did not read is `null` or less than `complete`. It is never a value that
 * could make a rule pass. A resource that the profile does not hold leaves no trace except that its section is `partial`.
 */

import { createHash } from 'node:crypto';
import type { ResourceBinding } from '../index.ts';
import { shortfalls, type Shortfall } from '../inventory/coverage.ts';
import { ResourceGraph } from '../inventory/graph.ts';
import { isToolKind, KIND_MAP, Locator } from '../inventory/identities.ts';
import type { Scope } from '../inventory/scope.ts';
import { verifySnapshot, type Snapshot as Scan } from '../inventory/snapshot.ts';
import type { EdgeKind, ResourceKind, ResourceNode } from '../inventory/types.ts';
import { digest, type Json } from '../policy/canonical.ts';
import { type Env, stamp } from '../policy/shape.ts';
import { COVERAGE, type Coverage, EXPECTED, type Expected, type Items, SNAPSHOT, type Section, SECTIONS, type Snapshot } from '../posture/model.ts';

/** The reads that a section rests on, by kind and operation. A section without an entry is not in the inventory at all. */
const RESTS_ON: Readonly<Partial<Record<Section, readonly (readonly [ResourceKind, string])[]>>> = {
  dns: [['dns_record', 'dns.list']], tls: [['zone', 'zones.get']],
  waf: [['security_policy', 'rulesets.zone_list'], ['security_policy', 'rulesets.account_list']],
  access: [['security_policy', 'access.apps'], ['security_policy', 'access.policies']],
  api_shield: [['security_policy', 'api_shield.config'], ['security_policy', 'api_shield.operations']],
  workers: [['worker', 'workers.list'], ['binding', 'workers.settings']],
  storage: [['d1_database', 'd1.list'], ['r2_bucket', 'r2.list'], ['kv_namespace', 'kv.list']],
};
const STATE: Readonly<Record<Shortfall['state'], Coverage>> = {
  complete: 'complete', partial: 'partial', failed: 'partial', denied: 'denied', blocked: 'denied', unsupported: 'unentitled', not_attempted: 'absent',
  default_jurisdiction_only: 'partial',
};
const worst = (all: readonly Coverage[]): Coverage => COVERAGE[Math.max(...all.map((item) => COVERAGE.indexOf(item)))]!;

type Dns = Items['dns'];
type Waf = Items['waf'];
type Access = Items['access'];
type Include = Access['policies'][number]['include'][number];
const DNS_TYPES: ReadonlySet<string> = new Set(['A', 'AAAA', 'CNAME', 'TXT', 'MX', 'NS', 'SRV', 'CAA'] satisfies Dns['type'][]);
const PHASES: Readonly<Record<string, Waf['phase']>> = { http_request_firewall_custom: 'custom', http_ratelimit: 'ratelimit', http_request_firewall_managed: 'managed' };
const ACTIONS: Readonly<Record<string, Waf['action']>> = {
  block: 'block', challenge: 'challenge', js_challenge: 'challenge', managed_challenge: 'challenge', log: 'log', skip: 'skip', execute: 'execute',
};
const DECISIONS: Readonly<Record<string, Access['policies'][number]['decision']>> = { allow: 'allow', deny: 'deny', bypass: 'bypass', non_identity: 'service_auth' };
/** Selectors that the security check can judge. A policy with another one is left out, and the section is then partial. */
const INCLUDES: Readonly<Record<string, Include>> = {
  everyone: 'everyone', any_valid_service_token: 'any_token', service_token: 'token', email: 'email', email_list: 'email', email_domain: 'domain',
  group: 'group', azureAD: 'group', gsuite: 'group', okta: 'group', 'github-organization': 'group', ip: 'ip', ip_list: 'ip',
};
const BINDINGS: Readonly<Record<string, Items['workers']['bindings'][number]['type']>> = {
  d1: 'd1', r2_bucket: 'r2', kv_namespace: 'kv', queue: 'queue', service: 'service', secret_text: 'secret_text', plain_text: 'plain_text',
};
const STORES: Readonly<Partial<Record<ResourceKind, Items['storage']['kind']>>> = { d1_database: 'd1', r2_bucket: 'r2', kv_namespace: 'kv' };
const REGIONS: Readonly<Record<string, NonNullable<Items['storage']['jurisdiction']>>> = { eu: 'eu', us: 'us', fedramp: 'fedramp', 'fedramp-high': 'fedramp', default: 'none' };
const HOST = /^(?:\*\.)?(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$/;
const WORD = /^[A-Za-z0-9_@./:*#-][A-Za-z0-9_@./:*# -]{0,127}$/;

const word = (node: ResourceNode, name: string): string | null => { const value = node.attrs[name]; return typeof value === 'string' ? value : null; };
const flag = (node: ResourceNode, name: string): boolean | null => { const value = node.attrs[name]; return typeof value === 'boolean' ? value : null; };
const words = (node: ResourceNode, name: string): readonly string[] | null => { const value = node.attrs[name]; return Array.isArray(value) ? value : null; };
const pick = <T extends string>(value: string | null, allowed: readonly T[]): T | null => ((allowed as readonly (string | null)[]).includes(value) ? (value as T) : null);

/** `24h`, `30m` or `1h30m` in whole hours, rounded up. Anything else is not known. */
export function hoursOf(text: string | null): number | null {
  const found = /^(?:(\d{1,4})h)?(?:(\d{1,6})m)?(?:(\d{1,8})s)?$/.exec(text ?? '');
  if (!text || !found) return null;
  const hours = Math.ceil(Number(found[1] ?? 0) + Number(found[2] ?? 0) / 60 + Number(found[3] ?? 0) / 3600);
  return hours <= 8760 ? hours : null;
}

export interface EvidenceInput {
  /** Session C's stored scan. It is verified again here. */
  readonly scan: Scan;
  /** The grants that the scan ran under. Host data. */
  readonly scope: Scope;
  /** The handles of the project, from `ConnectorAuthority.contextFor`. Nothing else may appear in the evidence. */
  readonly resources: readonly ResourceBinding[];
  readonly project: string;
  readonly environment: Env;
  /** Digest of the signed profile. */
  readonly profileDigest: string;
}
export interface Evidence {
  readonly snapshot: Snapshot;
  /** How many seen resources each section left out. Counts only, for the host's log. */
  readonly leftOut: Readonly<Record<string, number>>;
}

export function postureEvidence({ scan, scope, resources, project, environment, profileDigest }: EvidenceInput): Evidence {
  const verified = verifySnapshot(scan);
  if (verified.plane !== 'observed') throw new Error('only an observed scan is evidence');
  const graph = new ResourceGraph(verified);
  const locator = new Locator(graph, scope);
  // Files or a scan of other grants prove nothing about what is missing.
  if (!locator.provesAbsence) throw new Error('the scan was made under other grants');

  const handles = new Map<string, string>();
  const missing = new Set<ResourceKind>();
  for (const binding of resources) {
    const found = locator.locate(binding);
    if (found.status === 'matched') handles.set(found.node.ref, binding.ref);
    else if (found.status !== 'absent' && found.status !== 'kind_unknown') missing.add(kindOf(binding.kind));
  }
  const nodes = [...graph.nodes()];
  const from = (node: ResourceNode, kind: EdgeKind) => graph.edges(node.ref, 'out', kind);
  const leftOut: Record<string, number> = {};
  /** The project's own nodes. Any other one is counted, because a rule may have needed it. */
  const mine = (section: Section, wanted: (node: ResourceNode) => boolean): [ResourceNode, string][] => nodes.filter(wanted).flatMap((node) => {
    const ref = handles.get(node.ref);
    if (ref === undefined) leave(section);
    return ref === undefined ? [] : [[node, ref] as [ResourceNode, string]];
  });
  const leave = (section: Section): void => { leftOut[section] = (leftOut[section] ?? 0) + 1; };
  const policy = (type: string) => (node: ResourceNode): boolean => node.kind === 'security_policy' && node.attrs['policy_type'] === type;

  const dns = mine('dns', (node) => node.kind === 'dns_record').flatMap(([node, ref]): Dns[] => {
    const type = word(node, 'type');
    if (type === null || !DNS_TYPES.has(type) || !HOST.test(node.label)) { leave('dns'); return []; }
    const content = word(node, 'content_digest');
    return [{
      ref, name: node.label, type: type as Dns['type'], proxied: flag(node, 'proxied'),
      // The inventory keeps the class of the target, which does not say whether the target still exists.
      target: 'unknown',
      origin: content === null ? null : `org_${createHash('sha256').update(content).digest('hex').slice(0, 40)}`,
    }];
  });

  const tls = mine('tls', (node) => node.kind === 'zone').map(([node, ref]): Items['tls'] => {
    const settings = new Map((words(node, 'tls_settings') ?? []).map((entry) => entry.split('=', 2) as [string, string]));
    const https = settings.get('always_use_https');
    return {
      ref, mode: pick(settings.get('ssl') ?? null, ['off', 'flexible', 'full', 'strict']), min_version: pick(settings.get('min_tls_version') ?? null, ['1.0', '1.1', '1.2', '1.3']),
      always_https: https === 'on' ? true : https === 'off' ? false : null, hsts: null, certificate_days: null, dns_only_enforced: null,
    };
  });

  // Only entry points act by themselves. The inventory keeps no expression, so no host is known, and nothing here can pass.
  const waf = mine('waf', (node) => policy('ruleset')(node) && ['zone', 'root'].includes(word(node, 'ruleset_kind') ?? '') && Object.hasOwn(PHASES, word(node, 'phase') ?? '')).flatMap(([node, ref]): Waf[] => {
    const actions = words(node, 'actions');
    if (actions === null) { leave('waf'); return []; }
    return actions.flatMap((entry, index): Waf[] => {
      const off = entry.endsWith(' (disabled)');
      const name = off ? entry.slice(0, -' (disabled)'.length) : entry;
      if (!Object.hasOwn(ACTIONS, name)) { leave('waf'); return []; }
      return [{
        ref, level: node.zone === null ? 'account' : 'zone', phase: PHASES[word(node, 'phase')!]!, order: index + 1, action: ACTIONS[name]!, enabled: !off, log_only: null,
        // What a skip passes over is not kept either, so it may pass over everything.
        skips: name === 'skip' ? ['ratelimit', 'managed', 'remaining'] : [], hosts: null,
      }];
    });
  });

  const access = mine('access', policy('access_app')).flatMap(([node, ref]): Access[] => {
    const hosts = graph.edges(node.ref, 'in', 'protected_by').flatMap((edge) => graph.node(edge.from)?.attrs['hostname'] ?? []);
    const attached = from(node, 'executes').map((edge) => ({ order: edge.attrs['precedence'], policy: graph.node(edge.to)! }));
    const policies = attached.flatMap(({ order, policy: rule }): Access['policies'][number][] => {
      const decision = DECISIONS[word(rule, 'decision') ?? ''];
      const include = (words(rule, 'selectors') ?? []).filter((entry) => entry.startsWith('include:')).map((entry) => INCLUDES[entry.slice('include:'.length)]);
      return decision === undefined || typeof order !== 'number' || include.length === 0 || include.includes(undefined) ? []
        : [{ order, decision, include: [...new Set(include as Include[])], require_mfa: null }];
    });
    // A half-known application would look safer, or more open, than it is. A host or path that is not known leaves a gap.
    const known = hosts.filter((host): host is string => typeof host === 'string' && HOST.test(host));
    const open = verified.gaps.some((gap) => gap.subject === node.ref);
    if (known.length === 0 || policies.length !== node.attrs['policies']) { leave('access'); return []; }
    if (open) leave('access');
    return [...new Set(known)].map((host) => ({ ref, host, session_hours: hoursOf(word(node, 'session_duration')), policies }));
  });

  // The list of operations does not say which of them are saved, discovered or enforced, so there is nothing to judge yet.
  for (const node of nodes) if (policy('api_operation')(node)) leave('api_shield');

  const workers = mine('workers', (node) => node.kind === 'worker').map(([node, ref]): Items['workers'] => ({
    ref, workers_dev: flag(node, 'workers_dev'), preview_urls: null,
    bindings: from(node, 'has_binding').flatMap((edge) => {
      const binding = graph.node(edge.to)!;
      const name = word(binding, 'name');
      if (name === null || !WORD.test(name)) { leave('workers'); return []; }
      const [target] = from(binding, 'targets');
      const own = target === undefined ? null : (handles.get(target.to) ?? null);
      // Without a target in the inventory it is not known whose resource this is, and the check says so.
      return [{ name, type: BINDINGS[word(binding, 'type') ?? ''] ?? 'other', ref: own, owned: target === undefined || own !== null }];
    }),
  }));

  const storage = mine('storage', (node) => STORES[node.kind] !== undefined).map(([node, ref]): Items['storage'] => {
    const location = word(node, 'location');
    return { ref, kind: STORES[node.kind]!, dev_url: null, custom_domains: null, jurisdiction: REGIONS[word(node, 'jurisdiction') ?? ''] ?? null, location_hint: location === 'other' ? null : location, cors: null };
  });

  const items: { readonly [K in Section]: readonly Items[K][] } = { dns, tls, waf, access, api_shield: [], workers, storage, tokens: [], environments: [], dependencies: [] };
  const coverage = (section: Section): Coverage => {
    const reads = RESTS_ON[section];
    if (reads === undefined) return 'absent';
    // Session C knows which reads should have happened. One that never ran leaves no cell to look at.
    const short = reads.flatMap(([kind, operation]) => verified.accounts.flatMap((account) => shortfalls(verified, kind, account.alias, { operation })).map((item) => STATE[item.state]));
    const unsure = (leftOut[section] ?? 0) > 0 || reads.some(([kind]) => missing.has(kind));
    return worst(['complete', ...short, ...(unsure ? ['partial' as const] : [])]);
  };
  const sections = Object.fromEntries(SECTIONS.map((section) => {
    const state = coverage(section);
    return [section, { coverage: state, items: state === 'complete' || state === 'partial' ? items[section] : [] }];
  }));
  // The oldest read counts, so that evidence is never younger than any part of it.
  const oldest = Math.min(...[verified.createdAt, ...verified.cells.map((cell) => cell.observedAt)].map((at) => Date.parse(at)));
  const snapshot = SNAPSHOT({
    contract: 'gefi.cloudflare.posture-snapshot.v2', project, environment, profile_digest: profileDigest, taken_at: stamp(Math.floor(oldest / 1000)), sections,
  });
  return { snapshot, leftOut };
}

function kindOf(kind: string): ResourceKind {
  return isToolKind(kind) ? KIND_MAP[kind][0] : 'config';
}

/** Documents by their digest, for `AuthorityParts.posture`. The check compares the digest again, so this store is not trusted. */
export class EvidenceStore {
  readonly #documents = new Map<string, { readonly contract: 'snapshot' | 'policy'; readonly document: Snapshot | Expected }>();
  readonly #limit: number;
  constructor(limit = 100) { this.#limit = limit; }

  put(contract: 'snapshot' | 'policy', value: unknown): string {
    const document = contract === 'snapshot' ? SNAPSHOT(value) : EXPECTED(value);
    const key = digest(document as unknown as Json);
    this.#documents.delete(key);
    this.#documents.set(key, { contract, document });
    for (const old of this.#documents.keys()) { if (this.#documents.size <= this.#limit) break; this.#documents.delete(old); }
    return key;
  }

  readonly get = async (contract: 'snapshot' | 'policy', key: string): Promise<unknown> => {
    const found = this.#documents.get(key);
    return found?.contract === contract ? found.document : null;
  };
}
