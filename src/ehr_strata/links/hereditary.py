"""Hereditary link sources: family history, catalogue variants and relatives.

Three sources implement the ``LinkSource`` contract (ADR-0020) for three of
the four hereditary edge types. Each is pure: what it needs beyond the
records (the variant catalogue, a condition map, the relative links) is given
when it is built, and ``propose`` reads nothing else. Every edge they propose
has its destination in Tier 2 and is proposed in one direction only, the one
its name gives (``DIRECTED_EDGE_TYPES``, ``HEREDITARY_EDGE_TYPES``).

What an edge says
-----------------
An edge here says only that two records are related through a shared
identifier or a published association: "these two records carry the same
code", or "this GenCC submission, recorded in the catalogue for this ClinVar
variant, associates condition C with gene G". It never says that a variant
accounts for a problem, or anything about the patient's chances of anything
(project rule 4). Evidence keys and values are identifiers and source names
only: codes as ``terminology:code``, MONDO, HGNC, ClinVar and GenCC
identifiers, the names of the sources, and the relative link's identifier.
No name, title or classification wording from ClinVar or GenCC is copied into
evidence, so no OMIM-style title reaches it either (ADR-0012); a GenCC
classification appears as its CURIE, as GenCC publishes it.

Weights
-------
Every edge has weight ``1.0`` (:data:`WEIGHT`). A weight is a ranking signal
and may depend only on the two ends and the catalogue row; none of these
sources has a reason to rank one such relation above another yet, so none
does. In particular no weight depends on any other Tier 2 record.

Matching
--------
* ``condition_to_family_history`` (:class:`FamilyHistoryLinkSource`): from a
  problem/diagnosis entry about the patient to a family history entry (or any
  entry about a relative) in Tier 2 of the same EHR, once per code that both
  carry with the same terminology and code. The element path of the code is
  not compared.
* ``condition_to_variant`` (:class:`ConditionVariantLinkSource`): from a
  problem/diagnosis entry about the patient to an entry in Tier 2 of the same
  EHR that contains a ``CLUSTER.genomic_variant_result`` and has a text
  item ``("Variant", <value>)`` whose value is exactly the ``name`` of a
  catalogue row. "Variant" is the name of ELEMENT at0101 of
  ``CLUSTER.genomic_variant_result.v1`` (CKM mirror ``1801d13``), a
  DV_PARSABLE, which the flattener writes as a text item of the element's
  name and the value, without its path (ADR-0021). The generator writes the
  catalogue row's name verbatim as that value; the source compares it
  exactly, without trimming or case folding. The name is ClinVar's label for
  the allele, not asserted to be strict HGVS (ADR-0012 amendment).
  The problem's condition is matched to the MONDO identifier
  (``disease_curie``) of the catalogue's per-condition table (GenCC), which
  belongs to the same gene (``hgnc_id``) as the variant, in one of two ways
  only: the problem carries a ``MONDO`` code (``MONDO:0011450`` or
  ``0011450``), or one of its codes is a key of the ``condition_map`` given at
  construction. There is no terminology map in the repository (patient
  records will carry SNOMED CT from the IPS subset, ADR-0011; the catalogue
  carries MONDO), so the map is data a later issue supplies; without it a
  SNOMED CT problem matches nothing. One edge is proposed per GenCC
  submission row, with that row as evidence. Conditions are taken from the
  per-condition table only, never from ClinVar's phenotype fields (ADR-0012).

  Conditions are matched per variant, not per gene: only the rows of the
  variant's own catalogue row count. GenCC curates gene and condition, but
  the per-condition table keeps a GenCC submission for a variant only when
  ClinVar reports that condition for that variant, so a condition of another
  variant of the same gene is not one any source states for this variant.
  A variant result whose subject is a relative is never a destination: the
  edge is about the patient's own result.

  ``gencc_classification`` is the CURIE of the GenCC curation's
  classification of the gene and condition. It is provenance of that
  curation, kept so a reader can find the submission, and is never rendered
  as text about the patient.
* ``patient_to_relative`` (:class:`RelativeLinkSource`): from each entry a
  ``RelativeLink`` names in ``proband_entries`` (by versioned object ID and
  entry path) that is in Tier 2 of the proband's EHR, has a relative as its
  subject and carries the link's relationship code, to each record in Tier 2
  of the relative's EHR whose subject is the relative themself. Only open
  links give edges: ``disclosure_allowed`` exactly ``True`` for every link of
  the pair, and nothing malformed under the same link ID or pair; see
  :class:`RelativeLinkSource` and the amendment to ADR-0012.

``drug_to_variant`` is not proposed. The pharmacogenomic rows of the
committed catalogue name a drug only in ClinVar's free-text
``phenotype_list`` (for example ``warfarin response - Dosage``), and not on
every row; ``phenotype_ids`` holds MedGen identifiers of response phenotypes,
not of drugs. Nothing a medication record carries (a drug code with its
terminology) can be matched to a row without a map from drug codes to those
rows, and no such map is in the repository. Writing one would invent the
association, so the edge type waits for that data.

Same EHR
--------
``condition_to_family_history`` and ``condition_to_variant`` link records of
one EHR only: a relative's variant result is in the relative's own EHR
(ADR-0012), and reaching it from the patient's problem would bypass the
disclosure flag. The only edge between EHRs is ``patient_to_relative``.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Final, Self
from uuid import UUID

from pydantic import ValidationError

from ehr_strata.contracts import (
    CanonicalRecord,
    Coded,
    Edge,
    EntryRef,
    RelativeLink,
    TierAssignment,
)
from ehr_strata.data.variants import Variant, VariantCondition, load_catalogue, load_conditions

__all__ = [
    "FAMILY_HISTORY_ARCHETYPE",
    "GENOMIC_VARIANT_CLUSTER",
    "MONDO_TERMINOLOGY",
    "PROBLEM_ARCHETYPE",
    "VARIANT_ELEMENT_NAME",
    "WEIGHT",
    "ConditionVariantLinkSource",
    "FamilyHistoryLinkSource",
    "RelativeLinkSource",
]

_LOG = logging.getLogger(__name__)

WEIGHT: Final = 1.0
"""Weight of every edge these sources propose; see the module docstring."""

PROBLEM_ARCHETYPE: Final = re.compile(
    r"^openEHR-EHR-EVALUATION\.problem_diagnosis(?:-[^.]+)?\.v[0-9]+$"
)
"""``EVALUATION.problem_diagnosis`` in any version and any specialisation."""

FAMILY_HISTORY_ARCHETYPE: Final = re.compile(
    r"^openEHR-EHR-EVALUATION\.family_history(?:-[^.]+)?\.v[0-9]+$"
)
"""``EVALUATION.family_history`` in any version and any specialisation, as in
the Tier 2 rule of ``tier_model.yaml``."""

GENOMIC_VARIANT_CLUSTER: Final = re.compile(
    r"^openEHR-EHR-CLUSTER\.genomic_variant_result(?:-[^.]+)?\.v[0-9]+$"
)
"""``CLUSTER.genomic_variant_result`` in any version and any specialisation."""

VARIANT_ELEMENT_NAME: Final = "Variant"
"""Name of ELEMENT at0101 of ``CLUSTER.genomic_variant_result.v1`` (CKM mirror
``1801d13``), whose DV_PARSABLE the flattener writes as the text item
``(VARIANT_ELEMENT_NAME, value)``."""

MONDO_TERMINOLOGY: Final = "MONDO"
"""Terminology of a condition code that matches the catalogue directly."""

_MONDO_CURIE: Final = re.compile(r"^MONDO:[0-9]{7}$")


def _key(code: Coded) -> tuple[str, str]:
    return (code.terminology, code.code)


def _label(terminology: str, code: str) -> str:
    return f"{terminology}:{code}"


def _assigned(record: CanonicalRecord, assignments: Mapping[str, TierAssignment]) -> bool:
    return bool(assignments[record.record_id].tiers)


def _in_tier2(record: CanonicalRecord, assignments: Mapping[str, TierAssignment]) -> bool:
    return 2 in assignments[record.record_id].tiers


def _is_problem(record: CanonicalRecord) -> bool:
    """A problem/diagnosis entry whose subject is the patient."""
    return (
        PROBLEM_ARCHETYPE.match(record.provenance.archetype_node_id) is not None
        and not record.subject_is_relative
    )


def _is_family_history(record: CanonicalRecord) -> bool:
    """A family history entry, or any entry whose subject is a relative."""
    return (
        FAMILY_HISTORY_ARCHETYPE.match(record.provenance.archetype_node_id) is not None
        or record.subject_is_relative
    )


def _is_variant_result(record: CanonicalRecord) -> bool:
    """An entry that contains a genomic variant result cluster."""
    return any(GENOMIC_VARIANT_CLUSTER.match(a) for a in record.contained_archetypes)


def _problems(
    records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
) -> list[CanonicalRecord]:
    return [r for r in records if _assigned(r, assignments) and _is_problem(r)]


class FamilyHistoryLinkSource:
    """Proposes ``condition_to_family_history`` from a problem to family history.

    An edge goes from a problem/diagnosis entry about the patient, in any tier,
    to a family history entry, or another entry whose subject is a relative,
    in Tier 2 of the same EHR, once for every code (terminology and code) the
    two carry. Evidence: ``{"match": "same_code", "code": "<terminology>:<code>"}``.
    Weight :data:`WEIGHT`.
    """

    name: str = "hereditary_family_history"

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[Edge]:
        """Yield one edge per problem, family history entry and shared code."""
        histories = [r for r in records if _in_tier2(r, assignments) and _is_family_history(r)]
        for problem in _problems(records, assignments):
            codes = {_key(c) for c in problem.codes}
            for history in histories:
                if history.provenance.ehr_id != problem.provenance.ehr_id:
                    continue
                for terminology, code in sorted(codes & {_key(c) for c in history.codes}):
                    yield Edge(
                        src_record_id=problem.record_id,
                        dst_record_id=history.record_id,
                        edge_type="condition_to_family_history",
                        source=self.name,
                        evidence={"match": "same_code", "code": _label(terminology, code)},
                        weight=WEIGHT,
                    )


class ConditionVariantLinkSource:
    """Proposes ``condition_to_variant`` from a problem to a catalogue variant result.

    An edge goes from a problem/diagnosis entry about the patient, in any tier,
    to an entry in Tier 2 of the same EHR that contains a genomic variant
    result and names a catalogue variant by its ``name`` in the text item of
    :data:`VARIANT_ELEMENT_NAME`, for every
    GenCC submission row of that variant whose condition the problem carries
    (see the module docstring for how a problem's code is matched). Evidence,
    all identifiers or source names:

    ``match``
        ``same_identifier`` (a MONDO code) or ``condition_map``.
    ``problem_code``
        The problem's code, ``<terminology>:<code>``.
    ``condition``, ``gene``
        The row's ``disease_curie`` (MONDO) and ``hgnc_id``.
    ``clinvar_variation_id``, ``variant_source``
        The catalogue row's ClinVar VariationID, and ``ClinVar``.
    ``gencc_submission``, ``gencc_submission_version``
        The row's GenCC ``sgc_id`` and ``version_number``.
    ``gencc_classification``, ``gencc_submitter``
        The row's ``classification_curie`` and ``submitter_curie``, as GenCC
        publishes them.
    ``association_source``
        ``GenCC``.

    Weight :data:`WEIGHT`.
    """

    name: str = "hereditary_condition_variant"

    def __init__(
        self,
        catalogue: Iterable[Variant],
        conditions: Iterable[VariantCondition],
        condition_map: Mapping[tuple[str, str], str] | None = None,
    ) -> None:
        """Index the catalogue and check that its two tables agree.

        Args:
            catalogue: The catalogue rows (``load_catalogue()``).
            conditions: The per-condition rows (``load_conditions()``).
            condition_map: Codes of problem records, as ``(terminology,
                code)``, to the MONDO identifier of a condition. Supplied as
                data; no map is in the repository. Empty by default.

        Raises:
            ValueError: if two catalogue rows share a name or a VariationID, a
                condition row names a variant not in the catalogue or a gene
                other than the variant's, or the condition map has a blank
                key or a value that is not a MONDO identifier.
        """
        by_name: dict[str, Variant] = {}
        by_id: dict[int, Variant] = {}
        for variant in catalogue:
            if variant.name in by_name:
                raise ValueError(f"two catalogue rows share the name {variant.name!r}")
            if variant.variation_id in by_id:
                raise ValueError(f"two catalogue rows share VariationID {variant.variation_id}")
            by_name[variant.name] = variant
            by_id[variant.variation_id] = variant
        rows: dict[int, list[VariantCondition]] = defaultdict(list)
        for row in conditions:
            owner = by_id.get(row.variation_id)
            if owner is None:
                raise ValueError(
                    f"condition row {row.sgc_id} names VariationID {row.variation_id}, "
                    "which is not in the catalogue"
                )
            if row.hgnc_id != owner.hgnc_id:
                raise ValueError(
                    f"condition row {row.sgc_id} names gene {row.hgnc_id}; its catalogue "
                    f"row {row.variation_id} has gene {owner.hgnc_id}"
                )
            rows[row.variation_id].append(row)
        mapping: dict[tuple[str, str], str] = {}
        for key, curie in (condition_map or {}).items():
            terminology, code = key
            if not terminology.strip() or not code.strip():
                raise ValueError(f"condition map key {key!r} has a blank part")
            if not _MONDO_CURIE.match(curie):
                raise ValueError(f"condition map value {curie!r} is not a MONDO identifier")
            mapping[(terminology, code)] = curie
        self._variants: Mapping[str, Variant] = by_name
        self._conditions: Mapping[int, tuple[VariantCondition, ...]] = {
            variation_id: tuple(sorted(found, key=lambda r: r.sgc_id))
            for variation_id, found in rows.items()
        }
        self._condition_map: Mapping[tuple[str, str], str] = mapping

    @classmethod
    def from_committed_catalogue(
        cls, condition_map: Mapping[tuple[str, str], str] | None = None
    ) -> Self:
        """Build the source from the catalogue files shipped in the package."""
        return cls(load_catalogue(), load_conditions(), condition_map)

    def _conditions_of(self, code: Coded) -> dict[str, str]:
        """Return the MONDO identifiers ``code`` stands for, each with how it matched."""
        found: dict[str, str] = {}
        if code.terminology == MONDO_TERMINOLOGY:
            prefix = f"{MONDO_TERMINOLOGY}:"
            curie = code.code if code.code.startswith(prefix) else prefix + code.code
            if _MONDO_CURIE.match(curie):
                found[curie] = "same_identifier"
        mapped = self._condition_map.get(_key(code))
        if mapped is not None:
            found.setdefault(mapped, "condition_map")
        return found

    def _variants_of(self, record: CanonicalRecord) -> list[Variant]:
        names = {value for element, value in record.text_items if element == VARIANT_ELEMENT_NAME}
        return [self._variants[n] for n in sorted(names) if n in self._variants]

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[Edge]:
        """Yield one edge per problem code, variant result and matching GenCC row."""
        results = [
            (r, self._variants_of(r))
            for r in records
            if _in_tier2(r, assignments) and _is_variant_result(r) and not r.subject_is_relative
        ]
        for problem in _problems(records, assignments):
            matches = sorted(
                (_label(*_key(c)), curie, how)
                for c in problem.codes
                for curie, how in self._conditions_of(c).items()
            )
            for result, variants in results:
                if result.provenance.ehr_id != problem.provenance.ehr_id:
                    continue
                for variant in variants:
                    for row in self._conditions.get(variant.variation_id, ()):
                        for problem_code, curie, how in matches:
                            if row.disease_curie != curie:
                                continue
                            yield Edge(
                                src_record_id=problem.record_id,
                                dst_record_id=result.record_id,
                                edge_type="condition_to_variant",
                                source=self.name,
                                evidence={
                                    "match": how,
                                    "problem_code": problem_code,
                                    "condition": row.disease_curie,
                                    "gene": row.hgnc_id,
                                    "clinvar_variation_id": str(variant.variation_id),
                                    "variant_source": "ClinVar",
                                    "association_source": "GenCC",
                                    "gencc_submission": row.sgc_id,
                                    "gencc_submission_version": row.version_number,
                                    "gencc_classification": row.classification_curie,
                                    "gencc_submitter": row.submitter_curie,
                                },
                                weight=WEIGHT,
                            )


def _link_id_of(entry: object) -> str | None:
    """Return the link ID an entry names, if it names one as a non-blank string."""
    if isinstance(entry, RelativeLink):
        value: object = entry.__dict__.get("link_id")
    elif isinstance(entry, Mapping):
        value = entry.get("link_id")
    else:
        return None
    return value if isinstance(value, str) and value.strip() else None


def _pair_of(entry: object) -> tuple[UUID, UUID] | None:
    """Return the (proband, relative) EHR pair an entry names, if it names one."""
    if isinstance(entry, RelativeLink):
        fields: Mapping[str, object] = entry.__dict__
    elif isinstance(entry, Mapping):
        fields = entry
    else:
        return None
    try:
        return (UUID(str(fields["proband_ehr_id"])), UUID(str(fields["relative_ehr_id"])))
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def _parse_link(entry: object) -> RelativeLink | None:
    """Return ``entry`` validated as a :class:`RelativeLink`, or ``None``.

    A ``RelativeLink`` is validated again from its dump, so one made with
    ``model_construct`` (which skips validation) is refused like a mapping
    would be.
    """
    try:
        if isinstance(entry, RelativeLink):
            # warnings=False: a constructed link may hold values of the wrong
            # type; validation, not the serialiser, is what refuses them.
            return RelativeLink.model_validate(entry.model_dump(mode="json", warnings=False))
        if isinstance(entry, Mapping):
            return RelativeLink.model_validate(dict(entry))
    except (ValidationError, TypeError, ValueError, AttributeError):
        return None
    return None


class RelativeLinkSource:
    """Proposes ``patient_to_relative`` edges for disclosed relative links only.

    For every open relative link, an edge goes from each entry the link
    names in ``proband_entries`` that is given, is in Tier 2 of the proband's
    EHR, has a relative as its subject and carries the link's relationship
    code, to each record of the relative's EHR that is in Tier 2 and whose
    subject is the relative themself (``subject_is_relative`` false): the
    relative's own Tier 2 records (in practice their variant results), never
    the relative's family history
    about third people, and nothing outside Tier 2. The relationship code is
    a guard, not a selector: two siblings with the same code are told apart
    by the entries each link names. Evidence: ``{"relative_link": <link_id>,
    "relationship": "<terminology>:<code>", "disclosure": "allowed"}``.
    Weight :data:`WEIGHT`.

    The default is closed. When the source is built:

    * an entry that does not validate as a :class:`RelativeLink` (no flag, a
      flag other than the boolean ``True`` or ``False``, a missing or unknown
      field, no named entries, the same EHR twice, an object that is neither
      a mapping nor a ``RelativeLink``) gives no edge. If it names a link ID
      (a non-blank string), every entry with that link ID is closed; if it
      names a proband and a relative EHR, every link for that pair is closed;
    * a link ID given twice with different content is closed;
    * every link that names an entry also named by a link of the same
      proband to another relative's EHR is closed, whatever the flags;
    * every link for a (proband, relative) pair is closed if any link for
      that pair has ``disclosure_allowed`` other than ``True``.

    The edge joins records of two EHRs. Which EHR's ``replace_edges`` call
    carries it is the caller's decision (#31, ADR-0020), taken the same way
    on every rebuild.
    """

    name: str = "hereditary_relative"

    def __init__(self, relative_links: Iterable[object]) -> None:
        """Keep the open links among ``relative_links``.

        Args:
            relative_links: :class:`RelativeLink` objects or mappings of the
                same fields, read through the openEHR client or the
                generator's manifest beforehand.
        """
        seen: dict[str, RelativeLink] = {}
        closed_ids: set[str] = set()
        closed_pairs: set[tuple[UUID, UUID]] = set()
        relatives_of_entry: dict[tuple[UUID, EntryRef], set[UUID]] = defaultdict(set)
        for index, entry in enumerate(relative_links):
            link = _parse_link(entry)
            if link is None:
                _LOG.warning("relative link entry %d is malformed and gives no edge", index)
                link_id = _link_id_of(entry)
                if link_id is not None:
                    closed_ids.add(link_id)
                pair = _pair_of(entry)
                if pair is not None:
                    closed_pairs.add(pair)
                continue
            if link.disclosure_allowed is not True:
                closed_pairs.add((link.proband_ehr_id, link.relative_ehr_id))
            for ref in link.proband_entries:
                relatives_of_entry[(link.proband_ehr_id, ref)].add(link.relative_ehr_id)
            earlier = seen.setdefault(link.link_id, link)
            if earlier != link:
                closed_ids.add(link.link_id)
        # One entry of the proband is about one relative: an entry named by
        # links to two relatives closes every link that names it.
        ambiguous = {key for key, relatives in relatives_of_entry.items() if len(relatives) > 1}
        for link_id, link in seen.items():
            if any((link.proband_ehr_id, ref) in ambiguous for ref in link.proband_entries):
                closed_ids.add(link_id)
        for link_id in sorted(closed_ids & set(seen)):
            _LOG.warning("relative link %s is closed", link_id)
        self._links: tuple[RelativeLink, ...] = tuple(
            link
            for link_id, link in sorted(seen.items())
            if link_id not in closed_ids
            and (link.proband_ehr_id, link.relative_ehr_id) not in closed_pairs
            and link.disclosure_allowed is True
        )

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[Edge]:
        """Yield one edge per open link, named proband entry and relative's own record."""
        tier2 = [r for r in records if _in_tier2(r, assignments)]
        for link in self._links:
            relationship = (link.relationship_terminology, link.relationship_code)
            about = [
                r
                for r in tier2
                if r.provenance.ehr_id == link.proband_ehr_id
                and EntryRef.of_record(r) in link.proband_entries
                and r.subject_is_relative
                and r.relationship is not None
                and _key(r.relationship) == relationship
            ]
            own = [
                r
                for r in tier2
                if r.provenance.ehr_id == link.relative_ehr_id and not r.subject_is_relative
            ]
            for src in about:
                for dst in own:
                    yield Edge(
                        src_record_id=src.record_id,
                        dst_record_id=dst.record_id,
                        edge_type="patient_to_relative",
                        source=self.name,
                        evidence={
                            "relative_link": link.link_id,
                            "relationship": _label(*relationship),
                            "disclosure": "allowed",
                        },
                        weight=WEIGHT,
                    )
