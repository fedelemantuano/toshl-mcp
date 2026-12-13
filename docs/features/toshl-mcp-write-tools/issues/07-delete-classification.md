# 07. Delete categories and tags with reference-aware previews

Status: resolved

Blocked by: [03](03-delete-entries.md), [06](06-tag-usage.md)

[Feature specification](../spec.md)

## What to build

A user can remove an unused category or tag and can detach a used tag
after reviewing its impact. An affected budget blocks the deletion.

## Acceptance criteria

- [x] The preview shows affected entries and budgets for the target. References in inclusion or exclusion budget filters block deletion.
- [x] A category with entries requires reclassification first. Unverified usage is never treated as permission to delete.
- [x] A used tag can be deleted after its impact is confirmed and rechecked. If usage changes, return a refreshed preview without a deletion request.
- [x] Tests cover stale impact, blocked deletes, and allowed deletes through the MCP. An authorized Toshl test account establishes that affected entries survive tag deletion.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `high`
- Deletion spans resource references and reuses the reviewed preview workflow. Toshl’s actual tag detachment must be verified.

## Live verification

On 2026-12-12, a stdio session connected to an authorized Toshl test account
previewed the synthetic Tag with one verified Entry and zero verified Budget
references. After deletion, the same Entry retained its ID, amount, date,
Account, Category, and description, and its Tag was gone. The test confirmed
that both synthetic records were removed during cleanup.
