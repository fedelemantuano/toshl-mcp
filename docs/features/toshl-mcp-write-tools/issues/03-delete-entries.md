# 03. Delete one expense or income with a reviewed impact preview

Status: resolved

Blocked by: [01](01-create-entries.md)

[Feature specification](../spec.md)

## What to build

A client can obtain an impact preview, collect user confirmation, and delete
one expense or income, including a bank-synced entry where Toshl allows it.

## Acceptance criteria

- [x] The preview returns the exact entry and intended occurrence without writing to Toshl.
- [x] Deletion rechecks the target and impact. If they differ, the MCP returns revised details and makes no deletion request.
- [x] An unchanged preview can be executed and returns the affected ID. A recurring entry is deleted with the single-occurrence scope.
- [x] The ordinary entry tool directs transfer entries to the transfer deletion workflow.
- [x] Tests cover the default mode, the preview and execution contract, and the stale-preview and recurrence cases.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `high`
- The deletion workflow must handle a changed target, recurrence scope, and the division of responsibilities between server and client.
