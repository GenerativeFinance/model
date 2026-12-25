import { stack, why } from "./stack.ts";
const s=stack(); const p=s.publish(s.releaseOf([10,100])) as any; const f=s.approve(p[0]); s.approve(p[1]);
console.log(why(await s.call("cf_inspect", { ref: p[0].ref, view: "deployments", page: { limit: 20 } })));
console.log(why(await s.deploy(p[0],f)), s.refusals, JSON.stringify(s.book.report(p[0].planDigest)));
const t=stack({faults:[{kind:"lost_acknowledgement",operation:"storage_change.patch.queues"}]}); const [q]=t.publish(t.setting("queue-a",{ name: "queue-a", retentionSeconds: 86400, deliveryDelaySeconds: 5 })) as any;
console.log(why(await t.apply(q,t.approve(q))),JSON.stringify(t.book.report(q.planDigest)), t.ledger.stepsOf(q.planDigest).map(x=>x.state));
