# P3: Reference deployment with OpenTofu (optional)

- **Epic:** 9. Packaging and docs
- **Size:** M
- **Type:** implementation
- **Depends on:** P1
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
Optional and last. Needs the fellow's approval of OpenTofu (ADR-0010).

## Definition of Done
See `docs/DEFINITION_OF_DONE.md`. The first commit is a failing test for the first acceptance criterion.
