# A project loses its account grant

**When:** The provider answers `provider_forbidden` or `provider_unauthenticated`, or an owner says that the grant ended.

**Who:** project owner, operator

## Steps

1. Do not try another account, token or profile.
2. Run `cf_verify_identity` once. It says whether the credential is active. It cannot say what it may do.
3. The operator withdraws the profile (`OperatorActions.withdraw`, node `profile`). This is final for that profile version.
4. The project owner restores the grant at Cloudflare, or confirms that it is gone.
5. The issuer signs a **new** profile version with the resources that are left. The operator activates it.
6. Read one known resource with `cf_inspect` and compare it with the owner's statement.

**Expected:** Old profile: `denied`. Other projects go on. New profile: `ok`.

**Stop and escalate when:** The new grant covers more than the old one, or a resource belongs to another account.

**Escalate to:** project owner, then the account owner.

Rehearsed by `lost-account-grant` in [drill.ts](drill.ts), on synthetic data only.
