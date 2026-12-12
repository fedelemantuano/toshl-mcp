# 01. Create expenses and income with opt-in writes

Status: ready-for-agent

Blocked by: None

[Feature specification](../spec.md)

## What to build

A user can enable writes and create a single expense or income from an MCP client.
The result identifies the new Toshl entry or explains an uncertain outcome.

## Acceptance criteria

- [ ] A default stdio session exposes the existing read tools and refuses a create call. The opt-in session exposes the create tool.
- [ ] Create an expense and income with validated account, category, amount, date, and currency. Verify the signed Toshl amount and returned entry ID.
- [ ] A mismatched category or tag type and a missing permission produce a clear error without revealing credentials.
- [ ] After an ambiguous create response, report a verified entry or an unknown outcome without resubmitting the request. Two intentional identical entries remain valid.
- [ ] Cover the public tool and Toshl request behavior with a controlled HTTP boundary. Document startup and create usage.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `high`
- Startup behavior, the public tool contract, and recovery after a lost response must agree.
