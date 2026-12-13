# Give transfers dedicated write tools

Toshl exposes expenses, income and transfers through its entries API. The MCP
shares write tools for expenses and income, with an explicit kind on creation,
and provides dedicated write tools for transfers.

A transfer is one user action involving two linked entries and two accounts.
Giving it its own tools lets a caller supply both accounts and reason about
both sides of the operation without manipulating the individual entries.

[Toshl entry resource](https://developer.toshl.com/docs/entries/)
