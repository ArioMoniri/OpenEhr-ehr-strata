"""Temporary: makes the integration job fail so its artefact can be checked (#74).

This file is reverted in the next commit.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration


def test_forced_failure() -> None:
    raise AssertionError("forced failure to check the compose-logs artefact (#74)")
