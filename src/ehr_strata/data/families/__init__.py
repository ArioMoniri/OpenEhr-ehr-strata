"""The hereditary generator: synthetic families, Mendelian genotypes, family history (issue 12).

See ``inheritance`` for the genetics, ``load`` for what is written to
EHRbase on the 2020 IPS draft template and what it cannot hold (ADR-0012,
ADR-0024), and ``project`` for the family's entries on the project template,
variant results included (issue 125, ADR-0026).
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
