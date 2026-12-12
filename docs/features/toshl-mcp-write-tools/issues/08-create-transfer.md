# 08. Create same-currency and cross-currency transfers

Status: ready-for-agent

Blocked by: [01](01-create-entries.md)

[Feature specification](../spec.md)

## What to build

A user can move money between two accounts as one Toshl transfer. When
currencies differ, the recorded sides reflect the actual amounts supplied.

## Acceptance criteria

- [ ] A dedicated tool accepts distinct source and destination accounts and creates a linked transfer. Same-currency amounts are correct on both sides.
- [ ] A cross-currency request takes actual debited and credited amounts and currencies. Verify both values before reporting success.
- [ ] The result identifies both linked entries. A partial or unknown outcome is reported without a blind retry that could duplicate a side.
- [ ] Fixtures exercise both currency cases and a failed or uncertain provider response. An authorized Toshl test account verifies companion creation and both amounts.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `xhigh`
- The API documents a companion entry but leaves important creation and currency semantics implicit. Both sides require provider verification.
