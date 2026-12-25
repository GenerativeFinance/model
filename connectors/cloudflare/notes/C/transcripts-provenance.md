# Transcripts: source, history, provenance

Output of `node tests/C/transcript-provenance.ts` on invented data, `integration: mock`.

## 66 success: the deployed source is the reviewed build

```json
{"answer":{"contentDigest":"81373eca49d6c18d45948f12aa2bf48f37d209d4d2c739c273fc181dfffd283c","repoDigest":"81373eca49d6c18d45948f12aa2bf48f37d209d4d2c739c273fc181dfffd283c","match":true,"restrictedArtifact":null},"provider_requests":1}
```

## 66 mismatch: one byte differs

```json
{"answer":{"contentDigest":"b092eee6fd0d5d39e51b1f9539886ddda9c9f49c3e9ceba9b837624c3873f257","repoDigest":"81373eca49d6c18d45948f12aa2bf48f37d209d4d2c739c273fc181dfffd283c","match":false,"restrictedArtifact":null},"provider_requests":1}
```

## 66 denied: the host has not enabled source reads

```json
{"answer":{"error":"operation_disabled"},"provider_requests":0}
```

## 65 success: one queue over time. Seen, not readable, gone

```json
[{"asked_about":"hour -1","status":"not_recorded"},{"asked_about":"hour 0","status":"present"},{"asked_about":"hour 1","status":"unknown"},{"asked_about":"hour 2","status":"absent"}]
```

## 65 denied: the same questions after its revocation

```json
[{"asked_about":"hour -1","status":"not_recorded"},{"asked_about":"hour 0","status":"not_recorded"},{"asked_about":"hour 1","status":"not_recorded"},{"asked_about":"hour 2","status":"not_recorded"}]
```

## 65 denied: a handle of the wrong environment

```json
{"dev":"matched","prod":"wrong_environment"}
```

## 67 provenance: requests and answers. No answer permits a use

```json
[{"dataset":"synthetic-prices","use":"retrieval","cutoff":"2026-02-15T00:00:00Z","revision":"r1","outcome":"needs_admission","refusals":[]},{"dataset":"synthetic-prices","use":"retrieval","cutoff":"now","revision":"r2","outcome":"refused","refusals":["right_absent","specialist_not_approved"]},{"dataset":"synthetic-prices","use":"retrieval","cutoff":"2025-12-31T00:00:00Z","revision":null,"outcome":"refused","refusals":["no_revision_by_cutoff"]},{"dataset":"synthetic-prices","use":"training","cutoff":"2026-02-15T00:00:00Z","revision":"r1","outcome":"refused","refusals":["right_absent","specialist_not_approved"]},{"dataset":"synthetic-prices","use":"redistribution","cutoff":"2026-02-15T00:00:00Z","revision":"r1","outcome":"refused","refusals":["right_absent","specialist_not_approved"]},{"dataset":"synthetic-prices","use":"retrieval","cutoff":"2026-02-15T00:00:00Z","revision":"r1","outcome":"refused","refusals":["jurisdiction_not_covered"]},{"dataset":"synthetic-prices","use":"retrieval","cutoff":"2026-02-15T00:00:00Z","revision":"r1","outcome":"refused","refusals":["specialist_not_approved"]},{"dataset":"synthetic-features","use":"retrieval","cutoff":"now","revision":"r1","outcome":"needs_admission","refusals":[]},{"dataset":"synthetic-features","use":"training","cutoff":"now","revision":"r1","outcome":"refused","refusals":["right_absent","specialist_not_approved"]},{"dataset":"synthetic-unreviewed","use":"retrieval","cutoff":"now","revision":"r1","outcome":"refused","refusals":["right_absent","specialist_not_approved"]},{"dataset":"synthetic-other-team","use":"retrieval","cutoff":"now","revision":null,"outcome":"refused","refusals":["dataset_unknown"]},{"dataset":"synthetic-missing","use":"retrieval","cutoff":"now","revision":null,"outcome":"refused","refusals":["dataset_unknown"]}]
```

## Specialist with every record

```json
{"outcome":"needs_review","blockers":[]}
```

## Specialist without an owner

```json
{"outcome":"blocked","blockers":["owner_not_assigned"]}
```
