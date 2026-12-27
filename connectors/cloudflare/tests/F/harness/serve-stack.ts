/**
 * The full connector of `stack.ts` as an MCP server over stdio, for the Python tests: real policy, real handlers,
 * simulated provider. No credentials, no network. integration: mock
 *
 *     node --no-warnings tests/F/harness/serve-stack.ts [--scenario=NAME] [--who=agent|auditor] [--facts=FILE]
 *
 * `--facts` writes what only the host knows: handles, and two published plans, one of them with an approval, and the digests
 * of the stored scan and the owner's rules.
 */

import { writeFileSync } from 'node:fs';
import { CONNECTOR_LIMITS, connectorCatalogue } from '../../../mcp/connector.ts';
import { McpServer } from '../../../mcp/server.ts';
import { reserveStdout, serveStdio } from '../../../mcp/stdio.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { blockNetwork, credentialNames } from '../../../simulator/offline.ts';
import { realStack } from './stack.ts';

const option = (name: string): string | undefined => process.argv.find((argument) => argument.startsWith(`--${name}=`))?.split('=')[1];
const stop = (why: string): never => { process.stderr.write(`refusing to start: ${why}\n`); process.exit(2); };
if (credentialNames().length) stop('credential-like variables are set');
const scenario = SCENARIOS[option('scenario') ?? 'healthy'] ?? stop('unknown scenario');
const who = option('who') ?? 'agent';
if (who !== 'agent' && who !== 'auditor') stop('unknown caller');
reserveStdout();
blockNetwork();
const s = await realStack({ scenario, who: who as 'agent' | 'auditor' });
const facts = option('facts');
if (facts) {
  const [approved] = s.publish(s.setting('queue-a', { name: 'queue-a', retentionSeconds: 691_200, deliveryDelaySeconds: 5 }));
  const [waiting] = s.publish(s.setting('kv-a', { name: 'cache-b' }));
  const assess = s.assessable();
  writeFileSync(facts, JSON.stringify({ refs: s.refs, foreign: s.foreign, approved: { planDigest: approved!.planDigest, approvalRef: s.approve(approved!) }, waiting: { planDigest: waiting!.planDigest },
    assess: { snapshotDigest: assess.snapshotDigest, ruleSetDigest: assess.ruleSetDigest } }));
}
await serveStdio((send) => new McpServer(connectorCatalogue(), s.mcpHost, send, CONNECTOR_LIMITS), process.stdin, process.stdout);
