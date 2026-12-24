/** Offline demo server: the real MCP server and stdio transport over the simulated provider. No credentials, no network. */

import { serveStdio, reserveStdout } from '../../../mcp/stdio.ts';
import { McpServer } from '../../../mcp/server.ts';
import { blockNetwork, credentialNames } from '../../../simulator/offline.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { CATALOGUE } from './catalogue.ts';
import { common, ReferenceConnector } from './connector.ts';

const option = (name: string): string | undefined => process.argv.find((argument) => argument.startsWith(`--${name}=`))?.split('=')[1];
const found = credentialNames();
if (found.length && !process.argv.includes('--ignore-credentials')) {
  // Names only. Pass an empty environment, or the flag, once you have checked them.
  process.stderr.write(`refusing to start: credential-like variables are set (${found.length})\n`);
  process.exit(2);
}
const scenario = SCENARIOS[option('scenario') ?? 'healthy'];
if (!scenario) { process.stderr.write('unknown scenario\n'); process.exit(2); }
reserveStdout();
blockNetwork();
const profile = option('profile') === 'restricted' ? { tools: ['cf_capabilities', 'cf_list', 'cf_job'], kinds: ['worker'], sensitive: false } : {};
const connector = new ReferenceConnector(scenario, profile);
connector.log = (entry) => { process.stderr.write(`${JSON.stringify(entry)}\n`); };
// One finished job, prepared on the host side, so that `cf_job` has something to show.
if (scenario.name === 'healthy' && connector.profile.kinds.includes('zone_setting')) {
  const context = { principal: connector.profile.principal, policyRevision: connector.revision, correlationId: 'demo', deadlineAt: 0, signal: new AbortController().signal };
  const ref = connector.refFor('zone_setting', 'min_tls_version');
  const plan: any = await connector.invoke(context, 'cf_plan', common({ ref, action: 'update', desiredDigest: connector.store({ value: '1.2' }), baseDigest: await connector.baseDigest(ref) }));
  if (plan.data) {
    const { planDigest } = plan.data;
    await connector.invoke(context, 'cf_apply', common({ planDigest, approvalRef: connector.approve(planDigest, 'cf_apply'), idempotencyKey: 'demo-job-00000001' }));
  }
}
await serveStdio((send) => new McpServer(CATALOGUE, connector, send), process.stdin, process.stdout);
