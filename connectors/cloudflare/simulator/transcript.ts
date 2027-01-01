/** Record provider calls as digests and replay them. A replay that differs in any way is refused. */

import { sha256 } from './world.ts';
import type { ProviderRequest, ProviderResponse, SimulatedProvider } from './provider.ts';

export interface Entry { readonly method: string; readonly path: string; readonly request: string; readonly status: number | null; readonly response: string; readonly delivery?: ProviderResponse['delivery'] }
export interface Transcript { readonly schema: 'cf.simulator.transcript.v1'; readonly scenario: string; readonly seed: number; readonly entries: readonly Entry[]; readonly digest: string }

const bytes = (body: string | Uint8Array | undefined): string | Uint8Array => body ?? '';

/** Query values, bodies and tokens are kept only as digests. The path of a synthetic world is safe to show. */
async function step(provider: SimulatedProvider, request: ProviderRequest): Promise<{ entry: Entry; response: ProviderResponse | null; error?: unknown }> {
  const url = new URL(request.url);
  const head = { method: request.method, path: url.pathname, request: sha256(`${url.search}\n${sha256(bytes(request.body))}`) };
  try {
    const response = await provider.send(request);
    return { entry: { ...head, status: response.status, response: sha256(response.body), ...(response.delivery ? { delivery: response.delivery } : {}) }, response };
  } catch (error) {
    const code = error instanceof Error && 'code' in error ? String(error.code) : 'error';
    return { entry: { ...head, status: null, response: sha256(code) }, response: null, error };
  }
}

export class Recorder {
  readonly entries: Entry[] = [];
  readonly #provider: SimulatedProvider;
  constructor(provider: SimulatedProvider) { this.#provider = provider; }

  async send(request: ProviderRequest): Promise<ProviderResponse> {
    const { entry, response, error } = await step(this.#provider, request);
    this.entries.push(entry);
    if (!response) throw error;
    return response;
  }

  transcript(): Transcript {
    const { name: scenario, seed } = this.#provider.scenario;
    const body = { schema: 'cf.simulator.transcript.v1' as const, scenario, seed, entries: [...this.entries] };
    return { ...body, digest: sha256(JSON.stringify(body)) };
  }
}

/** Send the same requests to a fresh provider and return the first difference, or null. */
export async function replay(transcript: Transcript, provider: SimulatedProvider, requests: readonly ProviderRequest[]): Promise<string | null> {
  const { digest, ...body } = transcript;
  if (sha256(JSON.stringify(body)) !== digest) return 'transcript_digest';
  if (requests.length !== transcript.entries.length) return 'length';
  for (const [index, request] of requests.entries()) {
    const { entry } = await step(provider, request);
    if (JSON.stringify(entry) !== JSON.stringify(transcript.entries[index])) return `entry_${index}`;
  }
  return null;
}
