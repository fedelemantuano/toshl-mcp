# 08. Create same-currency and cross-currency transfers

Status: resolved

Blocked by: [01](01-create-entries.md)

[Feature specification](../spec.md)

## What to build

A user can move money between two accounts as one Toshl transfer. When
currencies differ, the recorded sides reflect the actual amounts supplied.

## Acceptance criteria

- [x] A dedicated tool accepts distinct source and destination accounts and creates a linked transfer. Same-currency amounts are correct on both sides.
- [x] A cross-currency request takes actual debited and credited amounts and currencies. Verify both values before reporting success.
- [x] The result identifies both linked entries. A partial or unknown outcome is reported without a blind retry that could duplicate a side.
- [x] Fixtures exercise both currency cases and a failed or uncertain provider response. An authorized Toshl test account verifies companion creation and both amounts.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `xhigh`
- The API documents a companion entry but leaves important creation and currency semantics implicit. Both sides require provider verification.

## Live verification

On 2026-12-12, a single Toshl create request produced reciprocal Entries and
verified account balance changes of −1 EUR and +1 EUR. The first EUR to USD
probe supplied a companion amount of 1.37 USD and Toshl credited 1 USD.
A second probe sent both Entries in the nominal source currency and fixed the
companion rate at 1 / 1.37. The reciprocal Entries then credited 1.37 USD to
the destination account and debited 1 EUR from the source account. The
operation marker was returned by the source Entry listing. Cleanup was
verified for the synthetic Entries and temporary Accounts.
