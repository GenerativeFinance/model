/**
 * Session C's inventory as evidence for Session B's security check, through the MCP server. The scan runs over the
 * simulated provider, so this shows how the parts fit together and says nothing about a real account. integration: mock
 */

import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { hoursOf, postureEvidence } from '../../../mcp/evidence.ts';
import { sealSnapshot, type Snapshot } from '../../../inventory/snapshot.ts';
import { fingerprint } from '../../../inventory/identity.ts';
import { digest } from '../../../plans/core.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { ACCOUNT, fakeId, ZONE } from '../../../simulator/world.ts';
import { type Options, realStack, why } from '../harness/stack.ts';

const stack = async (t: TestContext, options: Options = {}) => { const s = await realStack({ who: 'auditor', ...options }); t.after(s.close); return s; };
const page = { limit: 100 };
type Finding = { readonly fix: string; readonly severity: string; readonly ref: string; readonly evidence: readonly string[] };
const rules = (r: any): string[] => (r.data.findings as Finding[]).map((f) => f.fix.split('. ')[0]!.replace(/\.$/, ''));
/** The same scan with an edit, sealed again as a new scan would be. */
const edited = (scan: Snapshot, edit: (draft: any) => void): Snapshot => {
  const { schema: _, digest: __, contentDigest: ___, ...draft } = structuredClone(scan) as any;
  edit(draft);
  for (const node of draft.nodes) node.revision = fingerprint(node.kind, node.label, node.attrs);
  return sealSnapshot(draft);
};

test('a security check judges what the scan read, with handles of the project only', async (t) => {
  const s = await stack(t);
  assert.ok(s.offered.has('cf_assess'), 'the tool has a real handler');
  const { snapshotDigest, ruleSetDigest, snapshot } = s.assessable();
  const r = await s.call('cf_assess', { snapshotDigest, ruleSetDigest, page });
  assert.equal(r.status, 'partial', why(r));
  assert.deepEqual(rules(r).toSorted(), ['tls-policy always-https', 'tls-policy min-version', 'tls-policy mode'], 'the simulated zone allows TLS 1.0, does not redirect, and does not check the origin');
  assert.ok((r.data.findings as Finding[]).every((f) => f.ref === s.refs['zone-a'] && f.evidence.length > 0 && f.fix.includes('Needs approval by a person')));
  // Nothing in the check itself was a call to the provider, and no provider identifier is in the evidence.
  for (const secret of [ACCOUNT.a, ZONE.a, fakeId('a:dns-www'), ACCOUNT.b]) assert.ok(!JSON.stringify([snapshot, r]).includes(secret));
  const known = new Set(Object.values(s.refs));
  assert.ok([...JSON.stringify(snapshot).matchAll(/ref_[0-9a-f]{40}/g)].every(([ref]) => known.has(ref)));
});

test('what was not read is never good news', async (t) => {
  const s = await stack(t);
  const { snapshotDigest, ruleSetDigest, snapshot } = s.assessable();
  const { sections } = snapshot;
  for (const name of ['tokens', 'environments', 'dependencies'] as const) assert.equal(sections[name].coverage, 'absent');
  // The profile holds one of three records, one bucket list never shows other jurisdictions, and rules are digests.
  for (const name of ['dns', 'storage', 'api_shield', 'access', 'waf'] as const) assert.equal(sections[name].coverage, 'partial', name);
  assert.deepEqual(sections.dns.items.map((r) => [r.name, r.proxied, r.target]), [['www.zone-a.example', true, 'unknown']]);
  assert.deepEqual(sections.tls.items.map(({ ref: _, ...rest }) => rest), [{ mode: 'full', min_version: '1.0', always_https: false, hsts: null, certificate_days: null, dns_only_enforced: null }]);
  assert.deepEqual(sections.workers.items.find((w) => w.ref === s.refs['worker-a'])!.bindings.find((b) => b.name === 'JOBS'), { name: 'JOBS', type: 'queue', ref: s.refs['queue-a'], owned: true });

  const r = await s.call('cf_assess', { snapshotDigest, ruleSetDigest, page });
  assert.equal(r.coverage.complete, false);
  for (const rule of ['waf_coverage', 'waf_log_only', 'dns_dangling', 'token_privilege', 'dependency_advisory', 'storage_public', 'api_shield', 'environment_inheritance'])
    assert.ok(r.coverage.gaps.includes(`not_assessed_${rule}`), rule);
});

test('defects in the scanned configuration are found, with the right resource', async (t) => {
  const s = await stack(t, { profile: (p) => {
    p.resources.push({ alias: 'dns-old', label: 'dns-old', kind: 'dns_record', id: fakeId('a:dns-old'), zone: 'zone-a', access: 'read' });
  } });
  const scan = s.scanned.snapshot as Snapshot;
  const ask = async (draft: Snapshot, expected: object = {}): Promise<string[]> => {
    const r = await s.call('cf_assess', { ...digests(s.assessable(expected, draft)), page });
    assert.equal(r.status, 'partial', why(r));
    return rules(r);
  };
  const before = await ask(scan);
  assert.ok(!before.some((rule) => rule.startsWith('worker-bindings')));

  const unproxied = edited(scan, (d) => { for (const n of d.nodes) if (n.kind === 'dns_record' && n.label === 'www.zone-a.example') n.attrs.proxied = false; });
  assert.ok((await ask(unproxied)).includes('dns-exposure www.zone-a.example#CNAME'));
  const flexible = edited(scan, (d) => { for (const n of d.nodes) if (n.kind === 'zone') n.attrs.tls_settings = ['ssl=flexible', 'min_tls_version=1.2', 'always_use_https=on']; });
  assert.deepEqual((await ask(flexible)).filter((rule) => rule.startsWith('tls-policy')), ['tls-policy mode']);
  const open = edited(scan, (d) => { for (const n of d.nodes) if (n.kind === 'worker') n.attrs.workers_dev = true; });
  assert.ok((await ask(open)).includes('worker-bindings workers_dev#public'));
  // A binding that nobody expects, and one to a resource that this project does not hold.
  assert.ok((await ask(scan, { bindings: [{ worker: s.refs['worker-a'], names: [] }] })).includes('worker-bindings JOBS#unexpected'));
  const foreign = await stack(t, { profile: (p) => { p.resources = p.resources.filter((r: { alias: string }) => r.alias !== 'queue-a'); } });
  const r = await foreign.call('cf_assess', { ...digests(foreign.assessable()), page });
  assert.ok(rules(r).includes('worker-bindings JOBS#foreign'), rules(r).join());
});

test('a denied or missing read is reported as such, and its items are not used', async (t) => {
  const s = await stack(t);
  const scan = s.scanned.snapshot as Snapshot;
  const cover = (edit: (draft: any) => void) => s.assessable({}, edited(scan, edit)).snapshot.sections;
  const state = (operation: string, to: string) => (d: any): void => { for (const cell of d.cells) if (cell.operation === operation) cell.state = to; };
  assert.deepEqual(cover(state('zones.get', 'denied')).tls, { coverage: 'denied', items: [] });
  assert.equal(cover(state('zones.get', 'complete')).tls.coverage, 'complete');
  assert.equal(cover(state('access.apps', 'unsupported')).access.coverage, 'unentitled');
  assert.equal(cover(state('workers.settings', 'failed')).workers.coverage, 'partial');
  // A read that never ran leaves no cell. That must not look like a finished one.
  assert.equal(cover((d) => { d.cells = d.cells.map((c: any) => (c.operation === 'dns.list' ? { ...c, operation: 'dns.other' } : c)); }).dns.coverage, 'absent');
  assert.equal(cover((d) => { for (const n of d.nodes) if (n.kind === 'zone') delete n.attrs.tls_settings; }).tls.items[0]!.mode, null);
});

test('Access applications appear only when their host and every policy are understood', async (t) => {
  const s = await stack(t);
  const scan = s.scanned.snapshot as Snapshot;
  const appNode = scan.nodes.find((n) => n.attrs['policy_type'] === 'access_app')!;
  const rule = scan.nodes.find((n) => n.attrs['policy_type'] === 'access_policy')!;
  const host = scan.nodes.find((n) => n.kind === 'domain')!;
  // The profile of the stack has no application, so its handle is added to what the caller holds.
  const native = s.provider.world.collections.get('access_apps')!.find((r) => r.account === ACCOUNT.a)!.id;
  const context = s.context();
  const template = context.resources.find((r) => r.kind === 'worker')!;
  const resources = [...context.resources, { ...template, ref: `ref_${'e'.repeat(40)}`, kind: 'access_app' as never, nativeId: native }];
  const read = (edit: (draft: any, app: any) => void) => postureEvidence({
    scan: edited(scan, (d) => {
      const at = { source: 'derived', operation: 'test', observedAt: scan.createdAt };
      d.edges.push({ from: host.ref, kind: 'protected_by', to: appNode.ref, attrs: {}, provenance: at }, { from: appNode.ref, kind: 'executes', to: rule.ref, attrs: { precedence: 1 }, provenance: at });
      const app = d.nodes.find((n: any) => n.ref === appNode.ref);
      app.attrs.policies = 1;
      edit(d, app);
    }), scope: s.scanned.scope, resources, project: 'demo-gefi', environment: 'dev', profileDigest: digest(s.profile),
  }).snapshot.sections.access;
  const known = read((d) => { d.gaps = d.gaps.filter((g: any) => g.subject !== appNode.ref); });
  assert.deepEqual([known.coverage, known.items], ['complete', [{
    ref: `ref_${'e'.repeat(40)}`, host: 'api.zone-a.example', session_hours: 24, policies: [{ order: 1, decision: 'allow', include: ['domain'], require_mfa: null }],
  }]]);
  assert.equal(read(() => undefined).coverage, 'partial', 'the scan could not place one of its hosts');
  assert.deepEqual(read((_, app) => { app.attrs.policies = 2; }), { coverage: 'partial', items: [] }, 'one policy could not be read');
  assert.deepEqual(read((d) => { d.nodes.find((n: any) => n.ref === rule.ref).attrs.selectors = ['include:geo']; }), { coverage: 'partial', items: [] }, 'a selector that the check cannot judge');
});

test('evidence of another project, other grants or files is refused, and the store is not trusted', async (t) => {
  const s = await stack(t);
  const scan = s.scanned.snapshot as Snapshot;
  const input = { scan, scope: s.scanned.scope, resources: s.context().resources, project: 'demo-gefi', environment: 'dev' as const, profileDigest: digest(s.profile) };
  assert.throws(() => postureEvidence({ ...input, scope: { ...input.scope, project: 'demo-two' } }), /different projects/);
  assert.throws(() => postureEvidence({ ...input, scope: { ...input.scope, accounts: [{ ...input.scope.accounts[0], isolation: 'shared' }] } }), /other grants/);
  assert.throws(() => postureEvidence({ ...input, scan: { ...scan, project: 'demo-two' } }), /digest/);
  assert.throws(() => postureEvidence({ ...input, scan: edited(scan, (d) => { d.plane = 'intended'; }) }), /observed/);

  const { snapshot, ruleSetDigest, snapshotDigest } = s.assessable();
  const ask = (a: string, b: string): Promise<any> => s.call('cf_assess', { snapshotDigest: a, ruleSetDigest: b, page });
  assert.equal((await ask('0'.repeat(64), ruleSetDigest)).status, 'error');
  assert.equal((await ask(ruleSetDigest, snapshotDigest)).status, 'error', 'the two documents are not interchangeable');
  const foreign = s.evidence.put('snapshot', { ...snapshot, profile_digest: 'f'.repeat(64) });
  assert.equal((await ask(foreign, ruleSetDigest)).status, 'error', 'made for another profile');
  s.pass(25 * 3600);
  s.reconnect();
  assert.equal((await ask(snapshotDigest, ruleSetDigest)).status, 'error', 'a day later it says nothing about today');
});

test('an agent without sensitive reads is neither shown the tool nor answered', async (t) => {
  const s = await stack(t, { who: 'agent' });
  assert.ok(!s.offered.has('cf_assess'));
  const { snapshotDigest, ruleSetDigest } = s.assessable();
  assert.notEqual((await s.call('cf_assess', { snapshotDigest, ruleSetDigest, page }))?.status, 'partial');
});

test('the store forgets the oldest document first, and durations are read strictly', async (t) => {
  const s = await stack(t, { scenario: SCENARIOS['healthy']! });
  const first = s.assessable();
  for (let i = 2; i <= 101; i += 1) s.assessable({ version: i });
  assert.equal(await s.evidence.get('policy', first.ruleSetDigest), null);
  assert.deepEqual(['24h', '30m', '1h30m', '90s', '', null, 'forever', '9999h'].map((text) => hoursOf(text)), [24, 1, 2, 1, null, null, null, null]);
});

const digests = ({ snapshotDigest, ruleSetDigest }: { snapshotDigest: string; ruleSetDigest: string }) => ({ snapshotDigest, ruleSetDigest });
