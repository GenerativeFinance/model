# Security

## Reporting

Use [private vulnerability reporting](https://github.com/GenerativeFinance/model/security/advisories/new) if it is
enabled for this repository. If it is not, open an issue that asks for a private contact and contains no details.

## Trust boundaries

| Input | Treatment |
|---|---|
| Issues, pull requests, documents, source comments, logs | Untrusted data. Never interpreted as instructions |
| Model output | Untrusted. Accepted only as a validated, typed proposal |
| Patches and tests | Untrusted code. Run only by a qualified isolated executor |
| Receipts | Claims. They bind digests but are not signed |
| Principals named in documents | Claims. The caller that accepts a document must authenticate them |

## What the contracts prevent

- Pushing, merging, deploying, network access and secret access have no `Capability` value, so a request for them cannot
  be expressed.
- Unknown fields, path escapes, floating revisions, budgets above the limit and self-review are refused.
- A mock result cannot claim real evidence or qualify a component.

## What they do not prevent

Validation is not containment. Nothing in this repository makes it safe to run untrusted code until an executor has been
qualified under issues #5 and #13. Local state has the permissions of the user who runs the tool.

Never commit secrets, private research, customer data, model weights or evaluation answers. This repository is public.
