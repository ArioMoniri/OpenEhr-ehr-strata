"""The skip condition of the tests against the real model2vec model.

The model2vec backend is inactive until the licence decision recorded under
"Pending decision" in ADR-0006: its libraries are not declared and not
installed. The tests marked ``model`` therefore skip while the libraries are
missing, and only then. With the libraries installed they run, and a model
that cannot be loaded fails them.
"""

from __future__ import annotations

import pytest

from ehr_strata.embed.model2vec_backend import model2vec_available

requires_model2vec = pytest.mark.skipif(
    not model2vec_available(),
    reason=(
        "model2vec and huggingface-hub are not installed: the backend is inactive "
        "until the licence decision under 'Pending decision' in ADR-0006 (#21)"
    ),
)
"""Skip marker for the tests that load the real model."""
