# 09. Update and delete transfers as linked entries

Status: needs-info

Blocked by: [02](02-update-entries.md), [03](03-delete-entries.md), [08](08-create-transfer.md)

[Feature specification](../spec.md)

## What to build

A user can change or delete a transfer as one movement. The result
accounts for both entries and any partial or uncertain provider outcome.

## Acceptance criteria

- [x] A targeted update preserves untouched transfer data and verifies both linked entries, including the actual cross-currency amounts when the stored nominal amounts match.
- [ ] A targeted update preserves both stored nominal amounts and actual account amounts for existing transfers whose entries have different nominal amounts.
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

## Verification of different nominal amounts

A follow-up on 2026-12-12 used synthetic entries in a test EUR account and a
temporary USD account. With a debit of 1 EUR, both entry creation and a
versioned update recorded 1 USD despite an explicit companion
`transaction.amount` of 1.25 USD. A versioned update naming a separate
synthetic Entry as the companion returned HTTP 200 without creating a
reciprocal pair.

These operations did not establish a transfer with different stored nominal
amounts. A date or description edit for that representation still needs an
existing test pair and a provider operation that preserves both amounts. The
tool continues to refuse the write. All active synthetic records and the
temporary Account were removed. The test EUR Account reported a recalculated
balance matching its empty active ledger and initial balance.

On 2026-12-13, two one-row OFX imports into the test Accounts produced
reciprocal Entries with native amounts of -1 EUR and 1.08 USD and different
original dates. The exact reciprocal IDs and amounts were confirmed in
Toshl's deleted records after cleanup. The probe stopped before attempting a
metadata update because the active Entry list did not supply the expected
import identifiers. The deleted Entry details also omitted them. Future
verification can identify a synthetic pair by preflight isolation, a unique
marker, exact Account, date and amount on each side, and reciprocal Entry IDs.
Both Imports and the temporary USD Account were absent after cleanup. No
active probe Entries or import-scoped reviews remained. The EUR balance
matched the exact pre-probe balance across three checks.

The bounded OFX retry verified both native Entries and their reciprocal IDs
while active. A versioned PUT changed only the requested description in the
source payload and explicitly supplied the original companion amount. Toshl
returned HTTP 200 and updated both descriptions. It also reduced the USD
credit from 1.08 to 1.00 and moved the companion date from 2026-11-20 to
2026-11-19, the source date. The original IDs and exchange rate remained.
The destination balance changed with the credit. OPTIONS advertised HEAD,
DELETE, GET, OPTIONS and PUT for the Entry resource. A date-only write was
skipped after the description write changed unrequested fields. The MCP
continues to block that representation until a safe update is available.
Both Imports and the temporary USD Account were removed after the retry. No
active synthetic Entry or review remained, and the exact pre-probe EUR
balance was restored across three checks.

The MCP also refuses to revalue an existing different-nominal-amount
Transfer when the two Entries have different dates and the caller did not
supply a shared date. The new amounts can be expressed in a common nominal
currency, but this request would still expose the untouched companion date
to the same overwrite. A regression test verifies that no PUT is sent.
