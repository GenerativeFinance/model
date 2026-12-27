export interface PayoutNotice {
  payoutId: string;
  sequence: number;
  state: 'pending' | 'in_transit' | 'paid' | 'failed';
  failureCode?: string;
}

interface Snapshot {
  state: PayoutNotice['state'];
  failureCode: string | null;
  sequence: number;
  receivedAt: number;
}

interface ObjectState {
  storage: {
    get<T>(key: string): Promise<T | undefined>;
    put(key: string, value: unknown): Promise<void>;
  };
  blockConcurrencyWhile<T>(work: () => Promise<T>): Promise<T>;
}

const SNAPSHOT_KEY = 'snapshot';

export class PayoutTracker {
  private readonly state: ObjectState;
  private readonly clock: () => number;

  constructor(state: ObjectState, _env?: unknown, clock: () => number = Date.now) {
    this.state = state;
    this.clock = clock;
  }

  async record(notice: PayoutNotice): Promise<{ applied: boolean }> {
    const receivedAt = this.clock();
    return this.state.blockConcurrencyWhile(async () => {
      const current = await this.state.storage.get<Snapshot>(SNAPSHOT_KEY);
      if (current && notice.sequence <= current.sequence) return { applied: false };

      const snapshot: Snapshot = {
        state: notice.state,
        failureCode: notice.failureCode ?? null,
        sequence: notice.sequence,
        receivedAt,
      };
      await this.state.storage.put(SNAPSHOT_KEY, snapshot);
      return { applied: true };
    });
  }

  async describe(): Promise<{ state: string; retryable: boolean }> {
    const snapshot = await this.state.storage.get<Snapshot>(SNAPSHOT_KEY);
    if (!snapshot) return { state: 'unknown', retryable: false };
    return {
      state: snapshot.state,
      retryable: snapshot.state === 'failed' && snapshot.failureCode !== 'account_closed',
    };
  }
}
