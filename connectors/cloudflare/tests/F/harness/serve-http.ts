/** For `clients/real_clients.py`: the stand-in server over local HTTP. Prints its address and ends with its standard input. */

import { SCENARIOS } from '../../../simulator/fixtures.ts';
import { blockNetwork } from '../../../simulator/offline.ts';
import { common, ReferenceConnector } from './connector.ts';
import { listen, localHttp, logins, TOKENS } from './loopback.ts';

const connector = new ReferenceConnector(SCENARIOS['healthy']!);
// The finished job that the transcript reads, as in `serve.ts`.
const context = { principal: connector.profile.principal, policyRevision: connector.revision, correlationId: 'demo', deadlineAt: 0, signal: new AbortController().signal };
const ref = connector.refFor('zone_setting', 'min_tls_version');
const plan: any = await connector.invoke(context, 'cf_plan', common({ ref, action: 'update', desiredDigest: connector.store({ value: '1.2' }), baseDigest: await connector.baseDigest(ref) }));
const { planDigest } = plan.data;
await connector.invoke(context, 'cf_apply', common({ planDigest, approvalRef: connector.approve(planDigest, 'cf_apply'), idempotencyKey: 'demo-job-00000001' }));

const open = await listen((resource) => localHttp(resource, [connector], logins(resource, { [TOKENS.good]: { principal: connector.profile.principal } })));
blockNetwork(); // After the port is open: Node looks up even an address that is a number.
process.stdout.write(`${JSON.stringify({ url: open.resource, token: TOKENS.good })}\n`);
process.stdin.resume().on('end', () => { void open.close(); });
