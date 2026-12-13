"""A small ``LinkSource`` and an example input for the conformance suite.

``FakeSharedCodeSource`` links two records that carry the same code and are
in different sets of tiers, in both directions. It is a test double, not the
shared-code source of issue 28: it has no list of common codes and reads
nothing but its input. Nothing here is patient data; the codes are
placeholders in a ``local`` terminology.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence

from ehr_strata.contracts import CanonicalRecord, Coded, Edge, Tier, TierAssignment
from support.index_examples import EHR_A, EHR_B, coded, make_assignment, make_record
from support.link_source_suite import LinkExample


class FakeSharedCodeSource:
    """Proposes ``shared_code`` edges between records in different tiers."""

    name = "fake_shared_code"

    def propose(
        self, records: Sequence[CanonicalRecord], assignments: Mapping[str, TierAssignment]
    ) -> Iterator[Edge]:
        """Yield one edge per direction, code and pair of assigned records in different tiers."""
        for src in records:
            src_tiers = assignments[src.record_id].tiers
            for dst in records:
                dst_tiers = assignments[dst.record_id].tiers
                if src is dst or not src_tiers or not dst_tiers or src_tiers == dst_tiers:
                    continue
                shared = {(c.terminology, c.code) for c in src.codes} & {
                    (c.terminology, c.code) for c in dst.codes
                }
                for terminology, code in sorted(shared):
                    yield Edge(
                        src_record_id=src.record_id,
                        dst_record_id=dst.record_id,
                        edge_type="shared_code",
                        source=self.name,
                        evidence={"code": f"{terminology}:{code}"},
                        weight=1.0,
                    )


def shared_code_example() -> LinkExample:
    """Return records in every tier, one in another EHR and one unassigned.

    Records 1 (Tier 0), 2 and 3 (Tier 1) and 4 (Tier 2, EHR B) carry code
    ``x1``; record 5 carries it too but is unassigned. Record 6 (Tier 0) has
    only ``x2``; records 3 and 7 (Tiers 0 and 1) carry both, so they are
    linked twice in each direction, once per code.
    """
    x1, x2 = coded("x1"), coded("x2")
    layout: list[tuple[int, set[Tier], list[Coded]]] = [
        (1, {0}, [x1]),
        (2, {1}, [x1]),
        (3, {1}, [x1, x2]),
        (4, {2}, [x1]),
        (5, set(), [x1]),
        (6, {0}, [x2]),
        (7, {0, 1}, [x1, x2]),
    ]
    records: list[CanonicalRecord] = []
    assignments: dict[str, TierAssignment] = {}
    for n, tiers, codes in layout:
        record = make_record(n, ehr_id=EHR_B if n == 4 else EHR_A, codes=codes)
        records.append(record)
        assignments[record.record_id] = make_assignment(record, tiers)
    return LinkExample(records=tuple(records), assignments=assignments)
