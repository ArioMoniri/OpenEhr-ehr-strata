# P3: Reference deployment with OpenTofu (optional)

- **GitHub issue:** #54
- **Epic:** 9. Packaging and docs
- **Size:** M
- **Type:** implementation
- **Depends on:** #52 (P1)
- **Parallel group:** 11

## Goal
An optional reference deployment on AWS built only from open-source parts.

## Acceptance criteria
- [ ] `tofu validate` and `tofu plan` with a fake provider configuration pass in CI.
- [ ] No credentials, account IDs or state files are committed.
- [ ] The documentation says it is a reference, not a production design.

## Files owned
- `deploy/tofu/`
- `docs/DEPLOY.md`

## Note
Optional and last. OpenTofu approved 2026-12-13 (ADR-0010).

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
