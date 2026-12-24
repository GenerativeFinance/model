import { randomUUID } from "node:crypto";

type JobState = "queued" | "sending" | "sent" | "failed";
type Job = { id: string; accountId: string; minor: number; state: JobState; requestKey: string; tries: number };
type Send = (request: { accountId: string; minor: number; key: string }) => Promise<"ok" | "retry" | "rejected">;

export function payoutQueue(send: Send, maxTries = 3) {
  const jobs = new Map<string, Job>();

  function updateWhere(id: string, expected: JobState, patch: Partial<Job>): Job | null {
    const job = jobs.get(id);
    if (job?.state !== expected) return null;
    const next = { ...job, ...patch };
    jobs.set(id, next);
    return next;
  }

  function enqueue(id: string, accountId: string, minor: number) {
    const existing = jobs.get(id);
    if (existing) return existing;
    const job: Job = { id, accountId, minor, state: "queued", requestKey: randomUUID(), tries: 0 };
    jobs.set(id, job);
    return job;
  }

  async function run(id: string): Promise<JobState | "busy"> {
    const tries = (jobs.get(id)?.tries ?? 0) + 1;
    const job = updateWhere(id, "queued", { state: "sending", tries });
    if (!job) return "busy";
    const answer = await send({ accountId: job.accountId, minor: job.minor, key: job.requestKey }).catch(
      () => "retry" as const,
    );
    const outcome: Record<typeof answer, JobState> = {
      ok: "sent",
      rejected: "failed",
      retry: tries < maxTries ? "queued" : "failed",
    };
    updateWhere(id, "sending", { state: outcome[answer] });
    return outcome[answer];
  }

  return { enqueue, run, stateOf: (id: string) => jobs.get(id)?.state };
}
