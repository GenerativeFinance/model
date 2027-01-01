/**
 * Session A's connector as an offline MCP server over stdio, with the handlers of Sessions C and E where they are present:
 * simulated provider, no credentials, no network.
 *
 *     env -i PATH="$PATH" node --no-warnings mcp/offline.ts [--scenario=NAME] [--capabilities=R,S,P]
 *
 * The policy, journal and budget are Session A's in-memory demo parts, so nothing here protects a real account.
 */

import { createConnector } from '../index.ts';
import { demoPorts } from '../testing.ts';
import { SCENARIOS } from '../simulator/fixtures.ts';
import { blockNetwork, credentialNames } from '../simulator/offline.ts';
import { SimulatedProvider } from '../simulator/provider.ts';
import { sessionClock, simulatedContext, simulatedCredentials, SimulatedTransport } from '../simulator/transport.ts';
import { CONNECTOR_LIMITS, connectorCatalogue, ConnectorHost } from './connector.ts';
import { peerHandlers } from './handlers.ts';
import { offeredWithoutProfile } from './offer.ts';
import { McpServer } from './server.ts';
import { reserveStdout, serveStdio } from './stdio.ts';

function stop(reason: string): never { process.stderr.write(`refusing to start: ${reason}\n`); process.exit(2); }
const given = new Map<string, string>();
for (const argument of process.argv.slice(2)) {
  const [name, value, extra] = argument.split('=');
  if (name !== '--scenario' && name !== '--capabilities') stop('unknown option');
  if (!value || extra !== undefined || given.has(name)) stop('invalid or repeated option');
  given.set(name, value);
}
// The names are not printed. Start with an empty environment.
const names = credentialNames();
if (names.length) stop(`credential-like variables are set (${names.length})`);
const scenarioName = given.get('--scenario') ?? 'healthy';
const scenario = (Object.hasOwn(SCENARIOS, scenarioName) ? SCENARIOS[scenarioName] : undefined) ?? stop('unknown scenario');
// Read-only and planning. No option gives a capability that changes something.
const OFFERED = ['R', 'S', 'P'] as const;
const asked = (given.get('--capabilities') ?? OFFERED.join()).split(',');
if (!asked.every((c) => (OFFERED as readonly string[]).includes(c))) stop('only the capabilities R, S and P are offered');
const capabilities = OFFERED.filter((c) => asked.includes(c));

reserveStdout();
blockNetwork();
const provider = new SimulatedProvider(scenario);
const clock = sessionClock();
const ports = demoPorts(new SimulatedTransport(provider), {
  credentials: simulatedCredentials(provider), handlers: await peerHandlers({ project: 'demo-a', profile: 'demo-dev', env: 'dev', side: 'a' }, scenario),
});
const connector = createConnector({ clock });
const context = simulatedContext({ capabilities });
const host = new ConnectorHost({ invoke: connector.invoke, context: () => context, offered: () => offeredWithoutProfile(context, ports.handlers), ports, clock, log: (entry) => { process.stderr.write(`${JSON.stringify(entry)}\n`); } });
await serveStdio((send) => new McpServer(connectorCatalogue(), host, send, CONNECTOR_LIMITS), process.stdin, process.stdout);
