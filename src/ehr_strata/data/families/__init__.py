"""The hereditary generator: synthetic families, Mendelian genotypes, family history (issue 12).

See ``inheritance`` for the genetics and ``load`` for what is written to
EHRbase and what the 2020 IPS draft template cannot hold (ADR-0012, ADR-0024).
"""

from ehr_strata.data.families.inheritance import (
    Family,
    Genotype,
    Locus,
    Member,
    Mode,
    eligible_loci,
    generate_family,
    mode_of,
)
from ehr_strata.data.families.load import LoadedFamily, family_history_problem, load_family

__all__ = [
    "Family",
    "Genotype",
    "LoadedFamily",
    "Locus",
    "Member",
    "Mode",
    "eligible_loci",
    "family_history_problem",
    "generate_family",
    "load_family",
    "mode_of",
]
