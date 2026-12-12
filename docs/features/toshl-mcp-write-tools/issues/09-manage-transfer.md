# 09. Update and delete transfers as linked entries

Status: resolved

Blocked by: [02](02-update-entries.md), [03](03-delete-entries.md), [08](08-create-transfer.md)

[Feature specification](../spec.md)

## What to build

A user can change or delete a transfer as one movement. The result
accounts for both entries and any partial or uncertain provider outcome.

## Acceptance criteria

- [x] A targeted update preserves untouched transfer data and verifies both linked entries, including the actual cross-currency amounts.
- [x] A read-only deletion preview identifies both entries. A changed pair or changed impact requires review before deletion.
- [x] Success identifies both affected entries and verifies both sides. A partial, conflicting, or unknown result is explicit.
- [x] Automated tests cover same- and cross-currency, stale preview, and partial outcomes. An authorized Toshl test account establishes both sides of real update and delete behavior.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `xhigh`
- Two linked records, exchange values, provider-side update propagation, and ambiguous or partial deletion outcomes require careful verification.

## Live verification

On 2026-12-12, a single versioned Toshl update preserved both original Entry
IDs, their reciprocal references, dates, Accounts, and source metadata. It
propagated the new description to both Entries. The same-currency case
verified 2 EUR debited and 2 EUR credited. The EUR to USD case stored a fixed
rate of 0.8 and verified 2 EUR debited and 2.50 USD credited from the Account
balances. One DELETE of the outgoing Entry per case returned HTTP 204 and both
original Entry IDs were then absent. Cleanup of the test Entries and temporary
Accounts was verified.
