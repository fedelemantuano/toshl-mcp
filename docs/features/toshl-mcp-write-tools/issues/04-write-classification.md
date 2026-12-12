# 04. Create and edit categories and tags

Status: ready-for-agent

Blocked by: [01](01-create-entries.md)

[Feature specification](../spec.md)

## What to build

A user can create expense and income categories and tags, rename them,
and change a tag's primary category within the same type.

## Acceptance criteria

- [ ] Create an expense and income category and tag on an opt-in server and return stable IDs.
- [ ] Rename preserves the resource ID and existing values. A tag can move to a primary category of the same type.
- [ ] Reject a type change or mismatched category. Surface provider conflicts without overwriting another update.
- [ ] Creation reuses the established uncertain-outcome behavior. Verify both mode visibility and CRUD requests at the MCP boundary.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `medium`
- The work follows the established opt-in and write result patterns with a bounded classification schema.
