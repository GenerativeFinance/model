export interface ReleaseJob {
  batchId: string;
  tenantId: string;
  requesterId: string;
  requesterRole: string;
  notBefore: string;
}

interface Requester {
  id: string;
  tenantId: string;
  role: string;
}

const RELEASE_DELAY_SECONDS = 4 * 60 * 60;

export async function queueRelease(
  queue: Queue<ReleaseJob>,
  requester: Requester,
  batchId: string,
  now: Date,
): Promise<{ queued: boolean; notBefore?: string }> {
  if (requester.role !== 'treasurer') return { queued: false };
  const notBefore = new Date(now.getTime() + RELEASE_DELAY_SECONDS * 1000).toISOString();
  await queue.send(
    {
      batchId,
      tenantId: requester.tenantId,
      requesterId: requester.id,
      requesterRole: requester.role,
      notBefore,
    },
    { delaySeconds: RELEASE_DELAY_SECONDS },
  );
  return { queued: true, notBefore };
}
