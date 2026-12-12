# 02. Update expenses and income without overwriting existing fields

Status: resolved

Blocked by: [01](01-create-entries.md)

[Feature specification](../spec.md)

## What to build

A user can make a targeted correction to an existing expense or income,
including a bank-synced entry where Toshl supports it.

## Acceptance criteria

- [x] Changing the description, date, category, or another supported field preserves the other values.
- [x] Adding one tag preserves existing tags. Clearing them explicitly removes them. Tags and categories match the entry type.
- [x] Updating a recurring entry targets one occurrence explicitly. A transfer entry is routed to the dedicated transfer workflow.
- [x] A Toshl conflict produces a reviewable result. No automatic replay overwrites a conflicting update.
- [x] Tests exercise the MCP tool and the resulting Toshl behavior, including a bank-synced fixture.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `high`
- A partial MCP update has to preserve fields and provider version information when it maps onto the Toshl update request.
