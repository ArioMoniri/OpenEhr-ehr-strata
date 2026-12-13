# ADR-0009: REST and MCP libraries

## Decision
REST: FastAPI on uvicorn with Pydantic 2 models shared with the contracts.
MCP: the official Python SDK, `mcp` 2.3.x (MIT), using `MCPServer`, with stdio
and Streamable HTTP transports, targeting protocol revision 2026-07-28.

## Candidates for MCP
- **`mcp` 2.3.0** (2026-10-02), official, MIT (chosen). SDK 2.x also serves
  clients on the 2025 revisions.
- **`fastmcp` 4.2.9** (2026-12-12), Apache-2.0. Adds auth proxy, mounting and
  middleware we do not need. Rejected: several releases a week, with behaviour
  changes in patch releases.

## Evidence
- MCP specification changelog for 2026-07-28: protocol sessions and the
  `initialize` handshake removed, `server/discover` mandatory, HTTP+SSE
  transport deprecated.
- `mcp` 2.0.0 (2026-07-28) renamed `FastMCP` to `MCPServer` and depends on
  `httpx2`. Our own HTTP client therefore uses `httpx2` as well, to have one
  HTTP stack.
- FastAPI 0.168.0, Pydantic 2.14.4, uvicorn 0.56.0 (PyPI, December 2026).
- `httpx2` 2.18.1 (2026-12-07, BSD-3-Clause, github.com/pydantic/httpx2) is
  the current stable release and is the version pinned. PyPI, checked
  2026-12-13.

## Security notes
No regulator-issued guidance for MCP in healthcare was found. We follow the
OWASP MCP Top 10 items that apply: tools are read-only, outputs are bounded,
every call is audit-logged with the caller's scope, and tool descriptions are
static.
