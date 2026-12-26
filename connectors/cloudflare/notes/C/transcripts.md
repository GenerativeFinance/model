# Transcripts

Sanitized output of `node tests/C/transcript.ts` on invented data, `integration: mock`. Each issue has a success and a denied
control. The numbers in the headings are issue numbers.

## 65 success: one page of queues

```json
{"status":"ok","data":[{"ref":"ref_f9674207bc26bccbc5ae4f74ad59150ba4ed1d0a","kind":"queue","label":"queue-a","env":"dev","account":"acct-a","zone":null,"revision":"57b06d172b3c6bfd466742f8566ff26e6dfbbc1ab2665c3cb16e21de7d791916"}],"complete":true,"nextCursor":"(bound cursor)"}
```

## 65 denied: revoked profile

```json
{"error":"denied","provider_calls":0}
```

## 65 denied: handle of another project

```json
{"status":"error","error":{"code":"denied"}}
```

## 66 success: route to deployment, version and build

```json
{"routes":{"status":"complete","items":["domain app.demo.example: entry_point","route api.demo.example/*: entry_point"],"missing":[]},"split":[90,10,100]}
```

## 66 denied: bindings may not be read

```json
{"status":"partial","items":[],"missing":["binding: denied"],"settings_calls":0}
```

## 67 success: metadata, and an unknown migration ledger

```json
{"database":{"engine_version":"production","jurisdiction":"eu","migration_status":"unknown","schema_digest":"94e5f830a5932e3dd76b9d389589bba613b56845accd9999d7b6582e23c2e620","schema_objects":["table:users"]},"bucket":{"jurisdiction":"default","location":"weur","storage_class":"Standard","bytes_seen":30,"objects_complete":true,"objects_seen":2,"objects_undated":2,"prefixes_read":1,"storage_classes":["unknown=2"]}}
```

## 67 denied: no approval for schema, keys or objects

```json
{"gaps":["r2.objects","kv.keys","d1.schema"],"calls":0}
```

## 68 success: five families

```json
["workflow  flow-a","container  runner-a","ai_service vectorize index-a","ai_service ai_gateway gw-a","ai_service workers_ai_model @cf/demo/model"]
```

## 68 denied: gateway refused by policy, containers without a confirmed permission

```json
["ai_gateway.list: denied","containers.list: blocked"]
```

## 69 success: effective policy with all inputs present

```json
{"status":"known","rulesets":[{"ref":"ref_23a3b879bf1ca92ca427fff7536628d3abad4540","phase":"http_request_firewall_custom","level":"account","executes":["ref_1e400da27796e64011cf59d9455b4dc6e3599bb1"]},{"ref":"ref_f05874c2f3a93f5d2c83b6dd522be83df91f00de","phase":"http_request_firewall_custom","level":"zone","executes":[]}],"unordered":[],"missing":[]}
```

## 69 denied: account rulesets refused

```json
{"status":"undetermined","rulesets":[],"unordered":[],"missing":["rulesets.account_list","rulesets.account_list:denied"]}
```

## Drift after that refusal: nothing counts as deleted

```json
{"removed":0,"unknown":2}
```

## Cost of the full scan of the fixture

```json
{"calls":44,"bytes":7349,"pages":31}
```
