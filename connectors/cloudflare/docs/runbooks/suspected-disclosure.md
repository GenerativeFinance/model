# A secret or private data may have leaked

**When:** A token appears in a log, answer, issue or pull request; `integrity_failed` or `output_unsafe`; a call that nobody made in the provider's audit log.

**Who:** operator, credential owner, security owner

## Steps

1. **First** stop everything: `ledger.engageHalt()`. It needs no signature.
2. Do not copy the secret anywhere, not even to report it. Write down where it was seen, when, and the `auditId`.
3. The operator withdraws the credential generation. The credential owner deletes the token at Cloudflare at once, before the cause is known.
4. Rotate with [rotate-vault-handle.md](rotate-vault-handle.md).
5. Compare the provider's audit log with the ledger from the first possible moment. Each difference is a separate incident.
6. Remove the secret from where it was seen. Treat it as public anyway.
7. The operator releases the halt. Every profile is activated and every approval is given again.

**Expected:** During the halt every call gives `denied/halted`. After it a read is `ok` with the new generation.

**Stop and escalate when:** A call in the provider's log that the ledger does not know.

**Escalate to:** security owner. Tell the owners of affected data before the halt is released.

Rehearsed by `suspected-disclosure` in [drill.ts](drill.ts), on synthetic data only.
