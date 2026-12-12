# 09. Update and delete transfers as linked entries

Status: ready-for-agent

Blocked by: [02](02-update-entries.md), [03](03-delete-entries.md), [08](08-create-transfer.md)

[Feature specification](../spec.md)

## What to build

A user can change or delete a transfer as one movement. The result
accounts for both entries and any partial or uncertain provider outcome.

## Acceptance criteria

- [ ] A targeted update preserves untouched transfer data and verifies both linked entries, including the actual cross-currency amounts.
- [ ] A read-only deletion preview identifies both entries. A changed pair or changed impact requires review before deletion.
- [ ] Success identifies both affected entries and verifies both sides. A partial, conflicting, or unknown result is explicit.
- [ ] Automated tests cover same- and cross-currency, stale preview, and partial outcomes. An authorized Toshl test account establishes both sides of real update and delete behavior.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `xhigh`
- Two linked records, exchange values, provider-side update propagation, and ambiguous or partial deletion outcomes require careful verification.
