# Go back to a safe version

**When:** A release is unhealthy, or a change ended with `unknown_effect` or `mutation_outcome_unknown`.

**Who:** service owner, a reviewer who did not make the release

## Steps

1. Read the state first. After an unknown outcome wait a minute past the deadline, then read. **Never send the change again.**
2. Name the target exactly: Worker or Pages project, account, region, artifact digest and version. For Pages stop here: this connector does not change it.
3. Choose a version that was verified before. The newest old version is not always one.
4. Check that its code fits the present schema, bindings, lifecycle and secrets. If not, go to [data-incompatibility.md](data-incompatibility.md).
5. Make a **new** rollback plan. The reviewer approves exactly this plan. The approval of the release does not cover it.
6. Run it, read the running version back, and check health with another identity.

**Expected:** The running version is the approved one, and health confirms it. The report says that data was not restored.

**Stop and escalate when:** The version is not the expected one, health stays bad, or the answer is unknown a second time.

**Escalate to:** service owner. A person decides about a second attempt.

Rehearsed by `restore-safe-version` in [drill.ts](drill.ts), on synthetic data only.
