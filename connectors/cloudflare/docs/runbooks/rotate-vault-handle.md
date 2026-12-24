# Rotate the credential behind a vault handle

**When:** A planned rotation, an expiring credential, or step 4 of [suspected-disclosure.md](suspected-disclosure.md).

**Who:** credential owner, operator

## Steps

1. The credential owner makes a new token with the same or fewer permissions, for the same account, zones and environment.
2. Store it under the **same** handle. The vault raises its generation.
3. The operator withdraws the old generation (node `credential`, `<handle>#<generation>`).
4. Read one resource. The audit record must show the new generation.
5. Only then the credential owner deletes the old token at Cloudflare.

**Expected:** The read is `ok`, and `credential_generation` in the last record is one higher.

**Stop and escalate when:** `credential_unavailable`, `credential_inactive` or a permission error. There is no second credential to fall back to.

**Escalate to:** credential owner.

Rehearsed by `rotate-vault-handle` in [drill.ts](drill.ts), on synthetic data only.
