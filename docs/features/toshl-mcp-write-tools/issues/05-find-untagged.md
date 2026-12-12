# 05. Find untagged expenses and income

Status: ready-for-agent

Blocked by: None

[Feature specification](../spec.md)

## What to build

A user can request expenses and income with no tags in a period through
the existing entries tool.

## Acceptance criteria

- [ ] With the untagged filter, absent and empty tag lists match. Tagged entries and both sides of transfers are excluded.
- [ ] Matches on later pages in the requested period are returned. Existing calls without the filter keep their results.
- [ ] The filter is discoverable in the read-only tool schema and can be verified through an MCP call with a multi-page fixture.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `medium`
- This is a contained read change using the existing date and pagination behavior.
