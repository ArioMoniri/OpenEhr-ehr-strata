# ADR-0001: Language and tooling

## Decision
Python, `requires-python >= 3.12`, runtime and images on 3.14. Tooling: uv
(lock file and environments), ruff (lint and format), mypy in strict mode,
pytest with hypothesis, pre-commit.

## Candidates
- **Python** (chosen). The embedding ecosystem, the official MCP SDK and the
  evaluation tooling are Python-first.
- **Java/Kotlin.** Would allow direct use of the EHRbase openEHR SDK
  (validation, RM classes). Rejected: embedding and evaluation work would need
  a second language anyway, and we reach EHRbase only through REST.
- **TypeScript.** Good MCP support; weak for embeddings and evaluation.

## Evidence (2026-12-13)
- Python 3.14.11 is in the bugfix phase; 3.15.0 was released 2026-10-09 but
  onnxruntime 1.32.0 has no cp315 wheels yet (PyPI). numpy 2.5 needs 3.12.
- mypy 2.4.1 (2026-10-28). ty reached 1.0.0 only on 2026-12-01 and states that
  minor releases may add new type errors; rejected for now on maturity.
- uv 0.13.15, ruff 0.17.7, pytest 9.2.0, hypothesis 6.173.2 (PyPI).
- Test-only additions, current stable on PyPI, checked 2026-12-13: anyio
  4.16.0 (2026-11-01, MIT), whose pytest plugin runs the async tests and which
  `httpx2` already depends on, chosen over adding pytest-asyncio; PyYAML 6.0.4
  (2026-11-20, MIT), to read `compose.yaml` and other YAML files in tests.

## Consequences
CI matrix 3.12, 3.13, 3.14. Python 3.15 is added when onnxruntime supports it.
