# 07. Delete categories and tags with reference-aware previews

Status: ready-for-agent

Blocked by: [03](03-delete-entries.md), [06](06-tag-usage.md)

[Feature specification](../spec.md)

## What to build

A user can remove an unused category or tag and can detach a used tag
after reviewing its impact. An affected budget blocks the deletion.

## Acceptance criteria

- [ ] The preview shows affected entries and budgets for the target. References in inclusion or exclusion budget filters block deletion.
- [ ] A category with entries requires reclassification first. Unverified usage is never treated as permission to delete.
- [ ] A used tag can be deleted after its impact is confirmed and rechecked. If usage changes, return a refreshed preview without a deletion request.
- [ ] Tests cover stale impact, blocked deletes, and allowed deletes through the MCP. An authorized Toshl test account establishes that affected entries survive tag deletion.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `high`
- Deletion spans resource references and reuses the reviewed preview workflow. Toshl’s actual tag detachment must be verified.
