# ADR-0010: Licence policy

## Decision
Runtime dependencies must be under MIT, BSD, Apache-2.0, PostgreSQL, PSF,
ISC, 0BSD, Zlib or CC0-1.0 licences (the last three added 2026-12-14, see
the amendment below). A CI job fails on anything else unless it is listed here.

## Consequences found during planning
| Item | Licence | Decision |
|---|---|---|
| psycopg 3 | LGPL-3.0-only | Not used. Driver is asyncpg (Apache-2.0). |
| Terraform 1.17 | BUSL-1.1 | Not used. Reference deployment uses OpenTofu. |
| OpenTofu 1.13 | MPL-2.0 | **Exception approved 2026-12-13:** a tool we invoke, not code we ship. |
| hypothesis | MPL-2.0 | **Exception approved 2026-12-13:** test-only dependency. |
| pathspec | MPL-2.0 | **Exception approved 2026-12-13:** development-only dependency of mypy, never shipped. |
| tqdm | MPL-2.0 AND MIT | **Runtime exception approved 2026-12-14:** limited to the optional embedding extra `model2vec` (ADR-0006). |
| CKM archetypes and templates | CC BY-SA 4.0 | Kept in `third_party/ckm/` under their own licence, outside the Apache-2.0 grant. |
| LOINC | LOINC licence | Codes used with the required notice. |
| SNOMED CT | Affiliate licence | See ADR-0011. |
| Jina models, EmbeddingGemma 300m | Non-commercial or gated | Not used. |
| AGPL vector extensions | AGPLv3 | Not used. |

All three exceptions were approved by the fellow on 2026-12-13. The project proforma
names Terraform; OpenTofu reads the same configuration language.

pathspec (MPL-2.0) is a development-only exception, approved by the fellow on
2026-12-13 on the same terms as hypothesis. It is a transitive development-only
dependency of mypy, never imported by the package and never shipped.
`config/licence_allowlist.toml` lists it next to hypothesis, and
`make licences` refuses both outside the development set.

## Amendment 2026-12-14
Decided by the project owner on 2026-12-14 (recorded on issue #26), resolving
the two points ADR-0006 left pending:

1. **tqdm (MPL-2.0) is a runtime exception limited to the optional
   embedding extra.** tqdm 4.70.1 declares `MPL-2.0 AND MIT`; it is required
   by `model2vec` and `huggingface-hub`, the libraries of the `model2vec`
   extra. `config/licence_allowlist.toml` lists it under
   `[[runtime_exception]]` with that licence and `extra = "model2vec"`, and
   `make licences` refuses it if it is reached from `project.dependencies` or
   from any other extra, or if it declares another licence. An extra that
   refers back to the project itself (for example
   `all = ["ehr-strata[model2vec]"]`) counts as the content of the extra it
   names, so it is not another route. This is the only
   runtime exception. It adds no dependency: the extra is declared by the
   issue that re-enables the backend (ADR-0006), which also records tqdm in
   `NOTICE`, as for any shipped third-party code.
2. **0BSD, Zlib and CC0-1.0 are on the permissive list**, for every
   dependency, runtime or development. They are declared by `numpy` 2.5.5
   (`BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0`). All three ask less
   of a licensee than MIT does.

## Evidence
Licence fields on PyPI and repository LICENSE files, read 2026-12-13.
