"""Operational templates: read them and put them on EHRbase (issue 5).

The project's templates are OPT 1.4 files in ``third_party/ckm/templates/``
(CC BY-SA 4.0, see ``third_party/ckm/ATTRIBUTION.md``). EHRbase 2.40.0 accepts
OPT 1.4 only and has no way in the openEHR API to replace or remove a template:
a second upload of a template ID is answered with 409. Uploading is therefore
idempotent by comparison. On 409 the stored OPT is fetched and compared with
the file after XML canonicalisation (EHRbase stores the document re-serialised,
without its XML declaration and comments, so the bytes differ but the meaning
does not):

- the same template: reported as already present;
- a different template under the same ID: reported as a conflict, and nothing
  on the server is changed.

Every file is parsed before anything is sent, so a directory with one broken
file uploads nothing.
"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from ehr_strata.openehr.errors import ConflictError

DEFAULT_TEMPLATE_DIRECTORY = Path("third_party/ckm/templates")
"""Where the project's operational templates are, relative to the repository root."""

_NS = "{http://schemas.openehr.org/v1}"
_XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"


class InvalidTemplateError(ValueError):
    """A document is not an operational template that can be uploaded."""


@dataclass(frozen=True)
class OperationalTemplate:
    """What the project reads from an OPT 1.4 document.

    ``archetypes`` maps each archetype ID used anywhere in the template (its
    root included) to the at-codes the template's term definitions use for it.
    ``other_details`` holds the ``other_details`` of the template's description
    (licence, custodian, ``sem_ver`` and so on), by ``id``.
    """

    template_id: str
    uid: str | None
    concept: str | None
    root_rm_type: str
    root_archetype_id: str
    archetypes: Mapping[str, frozenset[str]]
    other_details: Mapping[str, str]


def parse_opt(document: str | bytes) -> OperationalTemplate:
    """Parse an OPT 1.4 document.

    Raises:
        InvalidTemplateError: the document is not XML, or not an operational
            template with a template ID and an archetyped definition.
    """
    try:
        root = ET.fromstring(document)
    except ET.ParseError:
        raise InvalidTemplateError("not an XML document") from None
    if root.tag != f"{_NS}template":
        raise InvalidTemplateError("not an operational template (root element is not template)")
    template_id = _text(root, "template_id/value")
    definition = root.find(f"{_NS}definition")
    if template_id is None:
        raise InvalidTemplateError("the template has no template_id")
    if definition is None:
        raise InvalidTemplateError("the template has no definition")
    root_rm_type = _text(definition, "rm_type_name")
    root_archetype_id = _text(definition, "archetype_id/value")
    if root_rm_type is None or root_archetype_id is None:
        raise InvalidTemplateError("the definition is not an archetype root")

    archetypes: dict[str, set[str]] = {}
    for node in [definition, *definition.iter()]:
        if node is not definition and node.get(_XSI_TYPE) != "C_ARCHETYPE_ROOT":
            continue
        archetype_id = _text(node, "archetype_id/value")
        if archetype_id is None:
            raise InvalidTemplateError("an archetype root has no archetype_id")
        codes = archetypes.setdefault(archetype_id, set())
        for term in node.findall(f"{_NS}term_definitions"):
            code = term.get("code")
            if code:
                codes.add(code)

    description = root.find(f"{_NS}description")
    other_details = {}
    if description is not None:
        for detail in description.findall(f"{_NS}other_details"):
            key = detail.get("id")
            if key:
                other_details[key] = (detail.text or "").strip()
    return OperationalTemplate(
        template_id=template_id,
        uid=_text(root, "uid/value"),
        concept=_text(root, "concept"),
        root_rm_type=root_rm_type,
        root_archetype_id=root_archetype_id,
        archetypes={key: frozenset(value) for key, value in archetypes.items()},
        other_details=other_details,
    )


def _text(element: ET.Element, path: str) -> str | None:
    """Return the stripped text at ``path`` (OPT namespace) below ``element``, if any."""
    found = element.find("/".join(f"{_NS}{part}" for part in path.split("/")))
    if found is None or found.text is None or not found.text.strip():
        return None
    return found.text.strip()


def canonical_xml(document: str | bytes) -> str:
    """Return the canonical form (C14N 2.0) of an XML document, for comparison.

    Comments, the XML declaration, whitespace around element text, namespace
    prefixes and attribute order do not change the result; any change of
    element, attribute or text content does.
    """
    data = document.encode("utf-8") if isinstance(document, str) else document
    # From bytes, so that an encoding declaration is honoured whatever the input.
    return ET.canonicalize(from_file=io.BytesIO(data), strip_text=True, rewrite_prefixes=True)


def find_templates(directory: Path) -> list[Path]:
    """Return the ``.opt`` files in ``directory``, sorted by name.

    Raises:
        FileNotFoundError: the directory does not exist or holds no ``.opt`` file.
    """
    if not directory.is_dir():
        raise FileNotFoundError(f"{directory} is not a directory")
    found = sorted(path for path in directory.glob("*.opt") if path.is_file())
    if not found:
        raise FileNotFoundError(f"no operational template (*.opt) in {directory}")
    return found


class UploadOutcome(StrEnum):
    """What happened to one template."""

    UPLOADED = "uploaded"
    ALREADY_PRESENT = "already present"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class UploadResult:
    """The outcome for one OPT file."""

    path: Path
    template_id: str
    outcome: UploadOutcome


class TemplateClient(Protocol):
    """The two calls of :class:`ehr_strata.openehr.OpenEhrClient` that uploading needs."""

    async def upload_template(self, opt_xml: str | bytes) -> str:
        """Upload an OPT and return its template ID; 409 is a ``ConflictError``."""
        ...

    async def get_template_opt(self, template_id: str) -> str:
        """Return the stored OPT of ``template_id``."""
        ...


async def upload_templates(client: TemplateClient, paths: Sequence[Path]) -> list[UploadResult]:
    """Upload every OPT in ``paths`` and return one result per file, in order.

    A conflict does not stop the others; the caller decides what it means
    (``strata templates upload`` exits non-zero).

    Raises:
        InvalidTemplateError: a file is not an operational template. Nothing is
            sent in that case; the message names the file.
        OpenEhrError: the server refused a template or could not be reached.
            Templates before it may have been uploaded already.
    """
    documents = []
    for path in paths:
        data = path.read_bytes()
        try:
            documents.append((path, data, parse_opt(data)))
        except InvalidTemplateError as exc:
            raise InvalidTemplateError(f"{path.name}: {exc}") from None
    results = []
    for path, data, template in documents:
        results.append(
            UploadResult(path, template.template_id, await _upload(client, data, template))
        )
    return results


async def _upload(
    client: TemplateClient, data: bytes, template: OperationalTemplate
) -> UploadOutcome:
    try:
        await client.upload_template(data)
    except ConflictError:
        stored = await client.get_template_opt(template.template_id)
        if canonical_xml(stored) == canonical_xml(data):
            return UploadOutcome.ALREADY_PRESENT
        return UploadOutcome.CONFLICT
    return UploadOutcome.UPLOADED
