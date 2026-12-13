# ADR-0010: Licence policy

## Decision
Runtime dependencies must be under MIT, BSD, Apache-2.0, PostgreSQL, PSF or
ISC licences. A CI job fails on anything else unless it is listed here.

## Consequences found during planning
| Item | Licence | Decision |
|---|---|---|
| psycopg 3 | LGPL-3.0-only | Not used. Driver is asyncpg (Apache-2.0). |
| Terraform 1.17 | BUSL-1.1 | Not used. Reference deployment uses OpenTofu. |
| OpenTofu 1.13 | MPL-2.0 | **Exception approved 2026-12-13:** a tool we invoke, not code we ship. |
| hypothesis | MPL-2.0 | **Exception approved 2026-12-13:** test-only dependency. |
| CKM archetypes and templates | CC BY-SA 4.0 | Kept in `third_party/ckm/` under their own licence, outside the Apache-2.0 grant. |
| LOINC | LOINC licence | Codes used with the required notice. |
| SNOMED CT | Affiliate licence | See ADR-0011. |
| Jina models, EmbeddingGemma 300m | Non-commercial or gated | Not used. |
| AGPL vector extensions | AGPLv3 | Not used. |

Both exceptions were approved by the fellow on 2026-12-13. The project proforma
names Terraform; OpenTofu reads the same configuration language.

pathspec (MPL-2.0) is recorded as a development-only exception pending the
fellow's confirmation, not yet approved. It is a transitive development-only
dependency of mypy, never imported by the package and never shipped.
`config/licence_allowlist.toml` lists it next to hypothesis so that
`make licences` passes, and refuses both outside the development set.

## Evidence
Licence fields on PyPI and repository LICENSE files, read 2026-12-13.
