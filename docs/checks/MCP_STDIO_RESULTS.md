# MCP stdio end-to-end test: results

Run 2026-12-04 with `scripts/e2e_check.py` against a disposable database
(`store_e2e_demo`), waitress on 127.0.0.1, `ASSISTANT_PROVIDER=offline`.
**68 checks passed, exit code 0.** The count covers the whole script, HTTP and MCP.

The MCP client is the Python MCP SDK's stdio client. **No third-party MCP client (a
desktop assistant, an editor) was tried.**

## Protocol operations exercised

| Operation | Checked |
|---|---|
| Start the server as a subprocess, `initialize` | Server name `store` |
| `tools/list` | 20 tools; every schema forbids extra properties; none accepts a user; no approval tool |
| `tools/call`, read-only | `search_products`, `search_suppliers`, `get_inventory_status`, `get_supplier_products`, `get_reorder_recommendations`, `investigate_shortage` |
| `tools/call`, invalid | Missing argument, wrong type, `user_id` argument: `VALIDATION_ERROR` |
| `tools/call`, write | `create_draft_purchase_order` only produces `AWAITING_CONFIRMATION` |
| Revoked token in a running session | `PERMISSION_DENIED`, empty tool list |
| Start with empty, invalid or revoked token | Server does not start |
| Close of stdin | Exit code 0 |
| Logging | All 11 calls recorded with channel `mcp` |

A personal token can read the HTTP API but cannot confirm a proposal or approve an order
(401 or 403), and the records stay unchanged.

## Not covered

- Role-based refusal over stdio: only roles that may use the assistant can hold a token,
  and those may use every tool. Revocation was the refusal tested. Per-role refusal is
  covered in-process by `tests/test_assistant.py::test_every_tool_follows_role_permissions`.
- The other 14 tools were listed but not called by this script.

## Running it

The script needs a running application on a disposable, migrated database with an
administrator; see its docstring. Never point it at your store: it creates records.

## Rerun and external client

Rerun on 2026-12-04 on a new disposable database after the drafting change: 68 checks passed.

## External client: MCP Inspector

2026-12-04. **MCP Inspector 2.17.0** (command-line mode), the official MCP project's client,
written in TypeScript and independent of this repository's Python SDK. It ran in WSL
(Ubuntu 22.04, Node 24.21.0; the package asks for 24.22.1 or later) because npm could not
reach its registry from Windows. It started the server as the Windows Python process, over
stdio, against a disposable database. Each command is a separate start, initialize,
request and shutdown.

| Check | Result |
|---|---|
| `tools/list` | 20 tools; all forbid extra properties; none takes a user; no approval tool |
| `search_products`, `get_inventory_status`, `investigate_shortage` | Succeeded |
| Missing argument, wrong type, `user_id` argument | `VALIDATION_ERROR` |
| `approve_purchase_order` | Refused by the client as not listed, so the server was not asked |
| `create_draft_purchase_order` | `AWAITING_CONFIRMATION`; no purchase order created |
| Revoked token | Connection closed; no tools listed, no call made |
| Logging | The 7 calls that reached the server are recorded with channel `mcp` |
| Shutdown | No server process left running |

Not covered: a desktop assistant or editor as the client, role-based refusal over stdio,
and the other 16 tools.
