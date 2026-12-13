# Definition of Done

An issue is done only when every item below is true. The reviewing agent checks
each one against the pull request and says which it verified.

1. **Acceptance criteria met.** Each criterion is covered by a test that was
   committed failing first (the first commit on the branch is the red test).
2. **Tests pass** locally and in CI. No skipped or xfail test without an issue
   number in the skip reason.
3. **Lint and type check clean** (`make lint`, `make typecheck`).
4. **Documented.** Public functions have docstrings; user-facing behaviour is
   described in `docs/`.
5. **Nothing forbidden added.** No real patient data (including de-identified
   real datasets), no secrets, no unpinned dependency. New third-party sources
   are recorded in `NOTICE` and, for data, in `data/SOURCES.md`.
6. **Provenance intact.** Every record the system returns still carries its
   composition UID and the path within the composition. The
   rebuild-from-CDR property test still passes.
7. **ADR added** under `docs/adr/` if the work involved a real decision.
8. **Independently reviewed** by an agent that did not write the change. The
   reviewer ran the tests itself. The pull request links and closes the issue.
9. **`CHANGELOG.md` updated.**

Additional items for epics 8 and 10: the files in `docs/presentation/` that the
change affects are regenerated from the real system, never edited by hand to
show numbers the system did not produce.
