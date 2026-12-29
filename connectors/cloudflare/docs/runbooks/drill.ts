/**
 * Carry out every runbook on synthetic data: Session B's real gate, ledger, register and restore, and Session D's
 * release rehearsals. Prints decisions and times, never a reference, key or token.
 *
 *     node docs/runbooks/drill.ts
 *
 * This is a rehearsal by a program. The drill of issue #85 needs a second person, and that one is `not_run`.
 */

import assert from 'node:assert/strict';
import { join } from 'node:path';
import { performance } from 'node:perf_hooks';

const load = (path: string): Promise<any> => import(new URL(`../../${path}`, import.meta.url).href);
export interface Step { readonly what: string; readonly expected: string; readonly observed: string }
export interface Exercise { readonly runbook: string; readonly steps: readonly Step[]; readonly passed: boolean; readonly ms: number }

export async function drill(): Promise<{ contract: string; integration: 'mock'; exercises: Exercise[]; independent_operator: 'not_run'; live_recovery: 'not_run' }> {
  const [{ World, sign, profileOf }, { digest }, { Ledger }, { backUp, restore }, { OperatorActions, readRegister, Register }, { SCENARIOS }, { certify }] = await Promise.all(
    ['tests/B/world.ts', 'policy/canonical.ts', 'policy/ledger.ts', 'audit/recovery.ts', 'audit/register.ts', 'release/certification/scenarios.ts', 'release/certification/certify.ts'].map(load));
  const exercises: Exercise[] = [];
  const withdrawal = (node: string, identity: string) => sign('operator', { contract: 'gefi.cloudflare.withdrawal.v1', node, identity });
  const exercise = async (runbook: string, work: (step: (what: string, expected: string, observed: unknown) => void, w: any) => Promise<void> | void): Promise<void> => {
    const w = new World([profileOf('demo-gefi'), profileOf('demo-two')]);
    const steps: Step[] = [];
    const started = performance.now();
    try {
      await work((what, expected, observed) => steps.push({ what, expected, observed: String(observed) }), w);
    } catch (error) {
      steps.push({ what: 'unexpected failure', expected: 'none', observed: String((error as { code?: string }).code ?? 'internal') });
    } finally { w.close(); }
    exercises.push({ runbook, steps, passed: steps.length > 0 && steps.every((s) => s.expected === s.observed), ms: Math.ceil(performance.now() - started) });
  };
  const outcome = (r: any): string => (r.status === 'ok' ? 'ok' : `${r.status}/${r.reason}`);
  const refused = (work: () => unknown): string => { try { work(); return 'accepted'; } catch (error) { return String((error as { code?: string }).code); } };

  await exercise('lost-account-grant', async (step, w) => {
    w.withdraw('profile', digest(w.profile()));
    const before = w.provider.touched;
    step('read with the lost grant', 'denied/profile_revoked', outcome(await w.send(w.read())));
    step('provider contacts', '0', w.provider.touched - before);
    step('activate the old profile again', 'profile_revoked', refused(() => w.ledger.activateProfile(sign('issuer', w.profile()))));
    step('the other project goes on', 'ok', outcome(await w.send(w.read({}, 'demo-two'), w.context('demo-two'))));
    w.activate(profileOf('demo-gefi', 'dev', (p: any) => { p.version = 2; }));
    step('read with the new profile', 'ok', outcome(await w.send(w.read())));
  });

  await exercise('rotate-vault-handle', async (step, w) => {
    const { handle } = w.profile().vault[0];
    step('read before', 'ok', outcome(await w.send(w.read())));
    w.vault.rotate(handle);
    w.withdraw('credential', `${handle}#1`);
    step('read with the new generation', 'ok', outcome(await w.send(w.read())));
    step('generation in the last record', '2', w.events().filter((e: any) => e.credential_generation !== null).at(-1)?.credential_generation);
    w.vault.withdraw(handle);
    w.credentials.forget();
    step('read while the vault has no credential', 'denied/credential_unavailable', outcome(await w.send(w.read())));
  });

  await exercise('suspected-disclosure', async (step, w) => {
    const { handle } = w.profile().vault[0];
    const raw = await w.vault.open(handle, 1).then((s: any) => s.use((x: string) => x));
    w.provider.reply = () => ({ outcome: 'ok', status: 200, body: { state: raw }, next: null, cost_microusd: 0 });
    const r = await w.send(w.read());
    step('an answer that holds the credential', 'withheld/integrity_failed', outcome(r));
    step('the credential in the result or the records', 'absent', JSON.stringify([r, w.events()]).includes(raw) ? 'present' : 'absent');
    w.ledger.engageHalt();
    w.withdraw('credential', `${handle}#1`);
    step('work during the halt', 'denied/halted', outcome(await w.send(w.read())));
    w.provider.reply = () => ({ outcome: 'ok', status: 200, body: { state: 'active' }, next: null, cost_microusd: 0 });
    w.vault.rotate(handle);
    w.release();
    for (const p of [...w.profiles.values()]) w.ledger.activateProfile(sign('issuer', p));
    step('read after rotation and release', 'ok', outcome(await w.send(w.read())));
  });

  await exercise('disable-connector', async (step, w) => {
    const plan = w.plan();
    const approval = w.approve(plan);
    w.ledger.engageHalt();
    const before = w.provider.touched;
    step('a read', 'denied/halted', outcome(await w.send(w.read())));
    step('an approved change', 'denied/halted', outcome(await w.send(w.change(plan, approval))));
    step('provider contacts', '0', w.provider.touched - before);
    step('release by the reviewer', 'signer_role_denied', refused(() => w.ledger.releaseHalt(sign('reviewer', { contract: 'gefi.cloudflare.halt-release.v1', halt_seq: w.ledger.status().halt_seq }))));
    w.release();
    step('a read before profiles are active again', 'denied/profile_unknown', outcome(await w.send(w.read())));
    for (const p of [...w.profiles.values()]) w.ledger.activateProfile(sign('issuer', p));
    step('the old approval', 'denied', (await w.send(w.change(plan, approval))).status);
    step('a read afterwards', 'ok', outcome(await w.send(w.read())));
  });

  await exercise('recover-audit-evidence', async (step, w) => {
    const register = new Register(join(w.dir, 'register.jsonl'), null, w.clock);
    register.note('epoch', String(w.ledger.status().epoch));
    const operator = new OperatorActions(w.ledger, register);
    await w.send(w.read());
    const noted = backUp(w.ledger, join(w.dir, 'backup'), register.entries(), w.now);
    const head = operator.withdraw(withdrawal('principal', 'demo-two-agent'));
    w.ledger.close();
    const lost = await w.send(w.read()).then(outcome, (e: any) => `error/${e.code ?? 'internal'}`);
    step('work without a ledger', 'stopped', lost.startsWith('ok') ? 'went on' : 'stopped');
    const entries = readRegister(register.path, head);
    const target = join(w.dir, 'restored.sqlite');
    step('restore without the register', 'register_required', refused(() => restore(join(w.dir, 'backup'), noted, target, [], w.keyring, w.clock)));
    step('restore with another digest', 'backup_invalid', refused(() => restore(join(w.dir, 'backup'), digest('other'), target, entries, w.keyring, w.clock)));
    const receipt = restore(join(w.dir, 'backup'), noted, target, entries, w.keyring, w.clock);
    step('withdrawals applied again', '1', receipt.withdrawals_replayed);
    w.adopt(new Ledger(target, w.keyring, w.clock));
    step('the restored ledger', 'denied/halted', outcome(await w.send(w.read())));
    step('its chain', 'intact', refused(() => w.ledger.journal.verify('demo-gefi')) === 'accepted' ? 'intact' : 'broken');
  });

  await exercise('interrupted-client', async (step) => {
    const [{ McpServer }, { ReferenceConnector, common }, { CATALOGUE }, fixtures] = await Promise.all(
      ['mcp/server.ts', 'tests/F/harness/connector.ts', 'tests/F/harness/catalogue.ts', 'simulator/fixtures.ts'].map(load));
    const connector = new ReferenceConnector(fixtures.SCENARIOS.healthy);
    const listen = async () => {
      const sent: any[] = [];
      const server = new McpServer(CATALOGUE, connector, (message: unknown) => sent.push(message));
      await server.receive({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2025-11-25' } });
      await server.receive({ jsonrpc: '2.0', method: 'notifications/initialized' });
      return { server, sent };
    };
    const gone = await listen();
    gone.server.close();
    const call = { jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name: 'cf_list', arguments: common({ kind: 'worker', page: { limit: 1 } }) } };
    await gone.server.receive(call);
    step('provider calls on the closed session', '0', connector.provider.calls.length);
    const resumed = await listen();
    await resumed.server.receive(call);
    step('read through the fresh session', 'ok', resumed.sent.at(-1)?.result?.structuredContent?.status);
    resumed.server.close();
    const lost = certify(SCENARIOS.filter((scenario: any) => scenario.id === 'rollback-answer-lost'));
    step('read back an unknown outcome without repeating the effect', 'as stated', lost.scenarios[0]?.passed ? 'as stated' : 'not as stated');
  });

  // The release rehearsals are Session D's. A runbook uses exactly the ones that show its steps.
  const rehearsals = (runbook: string, wanted: Readonly<Record<string, string>>) => exercise(runbook, (step) => {
    const chosen = SCENARIOS.filter((s: any) => s.id in wanted);
    const { scenarios } = certify(chosen);
    for (const [id, what] of Object.entries(wanted)) step(what, 'as stated', scenarios.find((s: any) => s.id === id)?.passed === true ? 'as stated' : 'not as stated');
  });
  await rehearsals('restore-safe-version', {
    'roll-back-unhealthy-release': 'an unhealthy release goes back to the known version and is read back', 'rollback-needs-its-own-approval': 'the approval of the release does not cover the rollback',
    'rollback-answer-lost': 'a lost answer is read back and nothing is sent twice', 'rollback-never-verified': 'a version that was never verified is refused', 'halted-release': 'nothing moves during a halt',
  });
  await rehearsals('data-incompatibility', {
    'rollback-schema-moved-on': 'a rollback to code that does not fit the schema is declined', 'rollback-binding-deleted': 'a rollback to code whose store is gone is declined',
    'rollback-says-nothing-about-data': 'a rollback without a statement about data is declined',
  });
  return { contract: 'cf.runbook.drill.v1', integration: 'mock', exercises, independent_operator: 'not_run', live_recovery: 'not_run' };
}

if (process.argv[1]?.endsWith('drill.ts')) {
  const report = await drill();
  process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
  assert.ok(report.exercises.every((e) => e.passed), 'a runbook did not go as written');
}
