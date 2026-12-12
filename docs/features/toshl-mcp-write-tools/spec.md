# Add write tools and tag cleanup to Toshl MCP

Status: ready-for-agent

## Problem Statement

Toshl MCP can read an account's data, but users currently switch to Toshl to
create entries, correct classifications, clean up tags, or manage transfers.
The Toshl API supports these changes. The MCP needs write tools with clear
results and predictable handling of existing data.

## Solution

Add opt-in create, update, and delete tools for categories, tags, expenses,
income, and transfers. Add read tools or filters for tag usage and untagged
expenses and income. An MCP client can prepare a set of proposed writes from a
CSV or another source using the same operations it uses for single requests.

## User Stories

1. As an existing user, I want my current configuration to stay read-only, so
   that an upgrade preserves my current permissions.
1. As an operator, I want to enable writes at server startup, so that I can
   choose which MCP instance exposes them.
1. As a user, I want missing token permissions explained, so that I can fix the
   configuration without exposing the token.
1. As a user, I want to create expense and income categories, so that I can
   organize both kinds of entries.
1. As a user, I want to create expense and income tags, so that I can apply
   consistent labels to entries.
1. As a user, I want to rename a category or tag in place, so that its existing
   relationships are preserved.
1. As a user, I want to change a tag's primary category within the same type,
   so that Toshl can suggest it under the right category.
1. As a user, I want to see a tag's use by entries and budgets, so that I can
   decide how to clean it up.
1. As a user, I want uncertain usage identified as such, so that I never mistake
   an incomplete inventory for an unused tag.
1. As a user, I want to see untagged expenses and income in a date range, so
   that I can decide what to classify.
1. As a user, I want to delete a category after reclassifying its entries,
   so that I can remove it while preserving those entries.
1. As a user, I want to know how many entries will lose a deleted tag, so
   that I can decide whether to proceed.
1. As a user, I want category and tag deletions blocked when a budget still
   refers to them, so that its filters keep working.
1. As a user, I want to record an expense with the actual amount, date,
   account, currency, and category, so that Toshl reflects the payment.
1. As a user, I want to record income with its own category and tags, so that
   Toshl reflects the money I received.
1. As a user, I want to change only the fields I name, so that updating a
   description or adding a tag preserves existing data.
1. As a user, I want to clear tags explicitly, so that I can remove them
   when that is the intended change.
1. As a user, I want to see a conflicting change before retrying an update,
   so that I can decide which values to keep.
1. As a user, I want to correct or delete a single recurring occurrence,
   so that the rest of the series is preserved.
1. As a user, I want to edit or delete existing bank-synced entries where
   Toshl allows it, so that I can correct my records.
1. As a user, I want to record a movement between my accounts as one transfer,
   so that it does not appear as independent spending and income.
1. As a user, I want to record the actual amounts debited and credited in
   different currencies, so that both accounts reflect the real exchange.
1. As a user, I want to update or delete a whole transfer, so that its two
   linked entries remain consistent.
1. As a user, I want a preview of the exact deletion and any affected records,
   so that I can confirm the impact in my MCP client.
1. As a user, I want to see revised impact if a record changes after a delete
   preview, so that I can review it again.
1. As a user, I want a client to preview a group of writes and ask for
   confirmation, so that I can correct the proposal before it begins.
1. As a user, I want each successful write to identify the affected Toshl
   resources, so that I can find and verify them.
1. As a user, I want a lost create response reconciled when possible, so that
   retrying does not duplicate an entry Toshl already accepted.
1. As a user, I want an unresolved write outcome reported clearly, so that
   I can decide whether to try again.
1. As a user, I want identical entries to be valid when I intentionally make
   them, so that duplicate protection preserves legitimate data.

## Implementation Decisions

- Retain the current transport and authentication. Enable write tools on the
  server only with the explicit `TOSHL_ENABLE_WRITES` startup option. Preserve
  the default behavior of existing read tools.
- Share write tools for Expense and Income, with an explicit kind on create.
  Use dedicated tools for Transfer actions. Work with stable Toshl IDs once the
  client has resolved the target. Validate classification type and account
  references before writing.
- Use partial intent at the MCP boundary. Preserve the current resource and
  its server version for Toshl updates. Handle conflicts as reviewable results.
  A tag addition preserves other tags, while an explicit clear removes them.
- Preserve the type of a Category or Tag on update. Allow a Tag to change its
  primary Category within that type.
- Create single Entries. For an existing recurring Entry, explicitly address
  one Occurrence when updating or deleting. Respect provider restrictions on
  bank-synced entries.
- On Transfer create, update, and delete, identify, correlate, and check both
  Entries before reporting success. Cross-currency operations take the actual
  source and destination amounts and currencies.
- Extend the entries read path with `has_tags=false`. Select Expense and Income
  entries with empty or absent tags from all pages in the requested period.
  Use the existing Link-header pagination convention.
- Show Tag usage in Entries and Budgets. Determine unused status from verified
  coverage. Missing counts provide no evidence of zero usage. Check both
  inclusion and exclusion references in Budgets.
- The client gathers human confirmation for deletions and groups of writes.
  A deletion has an MCP impact preview and a recheck at execution. A changed
  target or impact requires a new review. A category in use requires earlier
  reclassification. A tag in use can be deleted if the confirmed effect is
  detachment and the entries are preserved. A budget reference blocks either.
- Keep safe read retries. When a create may have reached Toshl, seek evidence
  of that exact operation and report an unknown outcome when unresolved.
  Avoid automatic resubmission in that case. Identical amounts, dates, and
  descriptions alone do not identify a create uniquely.

## Testing Decisions

- Check public MCP behavior through tool discovery, schema validation and tool
  calls with a controlled Toshl HTTP boundary. Cover tool visibility and denied
  writes with the default configuration, the opt-in path and a stdio smoke test.
- Reuse the repository's existing server and HTTP-client tests as prior art for
  registration, lifecycle, authentication, retries, and Link pagination. Use
  focused transport tests for requests that need exact assertions, such as
  recurrence scope, preservation of values in updates, and lost HTTP responses.
  Assert user-visible behavior and provider requests rather than private helpers.
- Verify no write when usage blocks deletion, the preview is stale, or the
  category, tag, or account is invalid. Verify untagged entries on later pages
  and both types of budget references. Simulate a create accepted by Toshl whose
  response is lost, with both verified and unknown outcomes.
- Use an authorized Toshl test account to verify that transfer create, update,
  and delete preserve both entry relationships and amounts for same- and
  different-currency accounts. Verify that deleting a used tag detaches it
  without deleting entries. Fixtures cover the MCP contract, and live checks
  establish these provider behaviors.

## Out of Scope

- File ingestion or a bulk-write endpoint in the MCP.
- Account and Budget writes, native category or tag merges, changes to a whole
  Recurring series, and changes to MCP hosting or transport.

## Further Notes

The agreed design is documented in the Toshl Finance glossary and the ADRs on
transfer tools and client confirmation. The live test for used Tag deletion
verified that the affected Entry survives. Live Transfer creation and update
verified both Entries and their account amounts, including fixed exchange
rates for Transfers across currencies. Live deletion verified that both Entries
are removed after one delete request. [Tag deletion verification](issues/07-delete-classification.md#live-verification) ·
[Transfer creation verification](issues/08-create-transfer.md#live-verification) ·
[Transfer update and deletion verification](issues/09-manage-transfer.md#live-verification)

- [Toshl Entries](https://developer.toshl.com/docs/entries/)
- [Toshl entry create](https://developer.toshl.com/docs/entries/create/)
- [Toshl entry update](https://developer.toshl.com/docs/entries/update/)
- [Toshl entry delete](https://developer.toshl.com/docs/entries/delete/)
- [Toshl Tags](https://developer.toshl.com/docs/tags/)
- [Toshl Budgets](https://developer.toshl.com/docs/budgets/)

## Implementation tickets

- [01. Create expenses and income with opt-in writes](issues/01-create-entries.md)
- [02. Update expenses and income without overwriting existing fields](issues/02-update-entries.md)
- [03. Delete one expense or income with a reviewed impact preview](issues/03-delete-entries.md)
- [04. Create and edit categories and tags](issues/04-write-classification.md)
- [05. Find untagged expenses and income](issues/05-find-untagged.md)
- [06. Verify tag usage across entries and budgets](issues/06-tag-usage.md)
- [07. Delete categories and tags with reference-aware previews](issues/07-delete-classification.md)
- [08. Create same-currency and cross-currency transfers](issues/08-create-transfer.md)
- [09. Update and delete transfers as linked entries](issues/09-manage-transfer.md)
