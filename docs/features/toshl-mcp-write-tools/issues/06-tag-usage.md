# 06. Verify tag usage across entries and budgets

Status: ready-for-agent

Blocked by: None

[Feature specification](../spec.md)

## What to build

A user can see which tags are in use and which are proven unused,
including references that occur only in a budget.

## Acceptance criteria

- [ ] Report tag usage by entries and budgets in a read tool. Identify whether the usage is verified.
- [ ] Count budget references from both inclusion and exclusion filters. An entry on a later page prevents an unused result.
- [ ] Absent counters, incomplete history, or a failed page never appear as verified zero usage.
- [ ] Test used, unused, budget-only, and unknown cases with the controlled HTTP boundary. Verify the result is available in read-only mode.

## Recommended implementation model

- **Model** `gpt-6.2-sol`
- **Thinking** `high`
- A reliable result must account for pagination, old records, budget exclusions, and incomplete or absent provider counts.
