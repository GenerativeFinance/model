/** Offline demo server: the real MCP server and stdio transport over the simulated provider. No credentials, no network. */

import { serveStdio, reserveStdout } from '../../../mcp/stdio.ts';
import { McpServer } from '../../../mcp/server.ts';
import { blockNetwork, credentialNames } from '../../../simulator/offline.ts';
import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { CATALOGUE } from './catalogue.ts';
import { ReferenceConnector } from './connector.ts';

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
await serveStdio((send) => new McpServer(CATALOGUE, connector, send), process.stdin, process.stdout);
