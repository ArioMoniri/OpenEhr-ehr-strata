# Test templates

Operational templates (OPT 1.4) used only by the integration tests of the
openEHR client (`tests/integration/test_openehr_client.py`). The project's own
templates are built by a later issue and do not live here.

## minimal_observation.opt

| | |
|---|---|
| Template ID | `minimal_observation.en.v1` |
| Source | https://github.com/ehrbase/ehrbase, file `service/src/test/resources/knowledge/opt/minimal_observation.opt` |
| Version | tag `v2.40.0`, commit `98e5737633b947405eee54264fe44798dd7fc0df` (2026-12-08) |
| Licence | Apache License 2.0, the licence of the EHRbase repository (`LICENSE` at that commit) |
| Copyright | not stated in the file: its `Copyright` field is empty and its `original_author` is "Not Specified". The Java sources of the repository at that tag carry the header "Copyright (c) 2024 vitasystems GmbH. This file is part of project EHRbase"; the repository's `NOTICE` says "EHRbase was developed in a collaborative effort between Vitasystems GmbH and Hannover Medical School." |
| Modification | none; the file is byte-identical to the source |
| SHA-256 | `f04d92a562441a8db6c828c997224ac1d2d3e0debee0d67a380e1d84d9178eb7` |

The template uses two archetypes, `openEHR-EHR-COMPOSITION.minimal.v1` and
`openEHR-EHR-OBSERVATION.minimal.v1`. They are EHRbase test archetypes: neither
is in the openEHR CKM mirror (github.com/openEHR/CKM-mirror at commit
`1801d13`, checked 2026-12-13), so this file is not CKM-derived and is not
under CC BY-SA 4.0; that is why it is kept here and not under
`third_party/ckm/`. It models nothing clinical and must not be used outside
tests.
