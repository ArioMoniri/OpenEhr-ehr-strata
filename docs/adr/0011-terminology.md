# ADR-0011: Terminology in published data

## Problem
Synthea output is full of SNOMED CT codes. Synthea's documentation calls its
output public domain, but its NOTICE says the SNOMED CT content is used under
US fair use and remains subject to the SNOMED affiliate licence. SNOMED CT is
free only in member territories. Türkiye does not appear in the member lists
found (unverified: snomed.org was unreachable; it appears in the 2025
joining-fee schedule, which suggests it is not a member). This repository is
public.

## Proposed decision (needs the fellow's and supervisor's confirmation)
1. Bulk generated cohorts are never committed. Only seeds and recipes are;
   anyone regenerating data does so under their own terminology licence.
2. Committed fixtures and documentation use SNOMED CT codes only from the free
   IPS Terminology subset (CC BY 4.0), with the required attribution. A CI
   guard checks committed data against an allow-list.
3. LOINC codes are used with the LOINC copyright notice.
4. HGVS expressions are used freely (nomenclature reported as CC0).

## Alternatives
- Keep Synthea's codes everywhere and add a notice. Rejected as the default
  because it publishes SNOMED content from a likely non-member territory.
- Replace SNOMED with local codes. Rejected: it removes the shared-code edge
  source's most realistic input.

## Open
The IPS Terminology download needs registration, and the current licence text
of the Global Patient Set is disputed between sources (CC BY 4.0 or
CC BY-ND 4.0). The fellow should confirm both, ideally with openEHR
International, which may hold a position on SNOMED use in community projects.
