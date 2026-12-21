# Toshl MCP

![A computer connected to a wallet by a red cable](docs/assets/social-preview.jpg)

[![PyPI - Version](https://img.shields.io/pypi/v/toshl-mcp)](https://pypi.org/project/toshl-mcp/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/toshl-mcp?color=blue)](https://pypistats.org/packages/toshl-mcp)

**Author:** [Fedele Mantuano](https://github.com/fedelemantuano)

MCP server that connects Codex, ChatGPT Desktop, Claude Desktop, and other
local MCP clients to the [Toshl Finance API](https://developer.toshl.com/docs/).
Transport: stdio. Auth: Toshl Personal Token via HTTP Basic Auth.

## Demo

![Claude uses Toshl MCP to compare grocery spending by store and chart monthly electricity costs](docs/assets/demo.webp)

[Watch the full demo (MP4, 53 seconds)](https://github.com/user-attachments/assets/a098586e-9711-46ae-a12a-8eb5f568403b)

## Tools

| Tool                      | Description                                                      |
| ------------------------- | ---------------------------------------------------------------- |
| `get_accounts`            | List accounts with balances                                      |
| `get_entries`             | List transactions with date, category, and tag filters           |
| `get_categories`          | List expense/income categories                                   |
| `get_tags`                | List tags                                                        |
| `get_tag_usage`           | Check a Tag's use in Entries and Budgets                         |
| `get_budgets`             | List budgets with current spending status                        |
| `get_summary`             | Toshl summary totals and averages for a date range               |
| `create_entry`            | Create a single Expense or Income with writes enabled            |
| `create_transfer`         | Create a Transfer between two active Accounts                    |
| `update_transfer`         | Edit a linked Transfer and verify both Entries                   |
| `preview_delete_transfer` | Preview the two Entries and Account amounts affected             |
| `delete_transfer`         | Recheck a preview and verify removal of both Transfer Entries    |
| `update_entry`            | Edit selected fields on a single Expense or Income               |
| `preview_delete_entry`    | Preview deletion of an Expense or Income with writes enabled     |
| `delete_entry`            | Recheck a preview and delete one Expense or Income               |
| `create_category`         | Create an expense or income Category with writes enabled         |
| `create_tag`              | Create an expense or income Tag with writes enabled              |
| `update_category`         | Rename a Category in place with writes enabled                   |
| `update_tag`              | Rename a Tag or change its primary Category with writes enabled  |
| `preview_delete_category` | Review a Category deletion and its Entry and Budget impact       |
| `delete_category`         | Recheck and delete a Category without Entry or Budget references |
| `preview_delete_tag`      | Review a Tag deletion and its Entry and Budget impact            |
| `delete_tag`              | Recheck and delete a Tag without Budget references               |

### `get_accounts`

Returns all Toshl accounts, including archived accounts. Each result includes
the account name, current and initial balances, currency, type, and status.

### `get_entries`

Returns transactions between the required inclusive `from_date` and `to_date`
arguments, both in `YYYY-MM-DD` format. The optional `category` argument filters
by category ID, while `tags` accepts comma-separated tag IDs.

Set `has_tags` to `false` to find Expenses and Income without Tags across
all pages in the requested period. Set it to `true` to find Expenses and
Income with at least one Tag. Either value excludes both sides of each
Transfer and works with the other filters. Omit `has_tags` for the regular
list of Entries, which can include Transfer sides.

Each entry includes its amount, currency, date, description, account, category,
and tags.

### `get_categories`

Returns expense and income categories. Use the optional `type` argument with
`expense` or `income` to return only that category type; omit it to return both.

Each category includes its ID, name, type, and deletion status.

### `get_tags`

Returns all user-defined Toshl tags. Each tag includes its ID, name, and whether
it applies to expenses or income.

### `get_tag_usage`

Omit `tag_id` to list usage for all Tags with one scan per collection, or
pass a `tag_id` from `get_tags` to check a single Tag. The tool is available
in read-only mode and uses the `tags:r`, `entries:r`, and `budgets:r` scopes.
It checks stored Entries across all dates and counts each Budget once if it includes or
excludes the Tag. Deleted records and generated occurrences are excluded.

The status is `used` when a reference was found, `unused` when both
collections were verified with zero matches, and `unknown` when no
reference was found and coverage is incomplete. Each collection reports
its count, whether it was verified, and a reason if coverage is incomplete.
An unverified positive count is a lower bound. An unverified count with no
observed matches is `null`.

Verified coverage requires complete pagination and an explicit Toshl usage
counter that matches the distinct records found in each collection. The Entry
scan covers all dates. Toshl documents an active Budget list and provides no
separate archived or inactive Budget selector, so the Budget counter
corroborates coverage. If a counter is missing from the Tag list, query a
single Tag to use the counters from its detail endpoint.
[Toshl Entries](https://developer.toshl.com/docs/entries/list/),
[Toshl Budgets](https://developer.toshl.com/docs/budgets/),
[Toshl Tag counters](https://developer.toshl.com/docs/tags/)

### `get_budgets`

Returns all budgets with their limits and current spending status. Each budget
includes its ID, name, limit, amount spent, currency, and inclusive start and
end dates.

### `get_summary`

Returns expense and income aggregates from Toshl's summary endpoint. The
`from_date` and `to_date` arguments use `YYYY-MM-DD` and are both inclusive.
Use the optional `currency` argument to request a specific output currency;
when omitted, Toshl uses the user's main currency.

The result contains `from_date`, `to_date`, `total_expenses`, `total_income`,
`net`, `avg_daily_expense`, `period_days`, and `entry_count`. `entry_count`
combines Toshl's expense and income counts, and the daily average uses the
inclusive number of days in the range.

### `create_entry`

Set `TOSHL_ENABLE_WRITES` to `"true"` alongside `TOSHL_TOKEN` in your MCP
client's environment configuration, then restart the server. The server
starts with read tools by default. To create entries, grant the
token `entries:rw` and read access to Accounts, Categories, and Tags.
The server checks Tags only when `tag_ids` is supplied with values.
[Toshl entry creation](https://developer.toshl.com/docs/entries/create/)

Resolve the IDs with `get_accounts`, `get_categories`, and `get_tags`.
Submit one entry with arguments such as:

```json
{
  "kind": "expense",
  "amount": 12.5,
  "date": "2026-12-10",
  "currency": "EUR",
  "account_id": "42",
  "category_id": "43",
  "tag_ids": ["44"],
  "description": "Groceries"
}
```

Choose `expense` or `income` and pass a positive amount for either. Toshl
receives a negative amount for an Expense. Use an active Account and a
Category and Tags of the same kind as the Entry. A supported entry currency
can differ from the Account currency. The Tag list and description are optional.

A successful result has `status: "created"` and the Toshl Entry `id`.
The server attaches a unique operation ID as Toshl metadata for each create.
If the response is lost, it searches for that operation and sets
`reconciled: true` when it can identify the Entry. If it reports
`status: "unknown"`, check Toshl before making another create call. The
server submits each call once, and identical Entries can be created
intentionally.

### `create_transfer`

Enable `TOSHL_ENABLE_WRITES` and grant the token `entries:rw` and read access
to Accounts. Use `get_accounts` to find two different active Accounts and
their currencies. For example, record a debit of 100 EUR and a credit of
108.25 USD with these arguments.

```json
{
  "source": {"account_id": "42", "amount": 100, "currency": "EUR"},
  "destination": {"account_id": "45", "amount": 108.25, "currency": "USD"},
  "date": "2026-12-10",
  "description": "Move savings"
}
```

Use a positive amount and the Account's own currency for each side. Pass
equal amounts for a same-currency Transfer. For a cross-currency Transfer,
Toshl stores both Entries in the source currency and uses a fixed exchange
rate to credit the destination Account. The tool calculates and verifies this
rate from the amounts supplied. Use the destination currency's supported
number of decimal places. The description is optional.

A result of `created` contains `source_entry_id` and `destination_entry_id`
after the server checks the two Entries, their reciprocal links, the
amounts, currencies, and Accounts, and any requested source description.
The server sends one create request and can reconcile a lost response by
its `operation_id`. `partial` means Toshl returned an Entry and the server
could not verify the linked pair or a requested description. `unknown` means
the server could not verify any Entry for the attempt. For either outcome,
check Toshl before calling `create_transfer` again.

### `update_transfer`

With writes enabled, pass either linked `entry_id`. Use `changes.date` or
`changes.description` to edit the Transfer. Use an empty description to clear
it. To revalue the Transfer, provide both positive amounts and both Account
currencies together. For example, change the debit to EUR 100 and the credit
to USD 108.25.

```json
{
  "entry_id": "51",
  "changes": {
    "source_amount": 100,
    "source_currency": "EUR",
    "destination_amount": 108.25,
    "destination_currency": "USD"
  }
}
```

The two Accounts stay linked. Same-currency amounts must agree. On a
cross-currency update, Toshl uses a fixed exchange rate to credit the amount
in the destination Account's currency. A recurring update applies to one
Occurrence. When the Entries store different nominal amounts, a date or
description change that would need to preserve those amounts is blocked.
Toshl can overwrite the companion amount and date in that representation.
A revaluation is also blocked if it would replace a different companion
date that the caller did not ask to change.

The MCP sends one update and checks both original Entry IDs, their links,
and their Account amounts. The result names both IDs. `unchanged` means the
Transfer already has the requested values. `conflict`, `partial`, and
`unknown` call for reviewing both Entries in Toshl before retrying.
[Toshl entry update](https://developer.toshl.com/docs/entries/update/)

### `preview_delete_transfer` and `delete_transfer`

With writes enabled, preview a deletion by passing either linked
`entry_id`. Present both Entries, their Accounts, and `account_amount`
and `account_currency` for each side to the user. For a recurring
Transfer, the preview covers one Occurrence. After the user confirms, pass
the Entry ID and `preview_token` to `delete_transfer`.

The server rechecks both Entries and the preview's impact before issuing
one delete request. A `stale_preview` requires renewed review and
confirmation. A `deleted` result confirms both Entries are gone. A
`partial` result identifies which Entry remains. A `conflict` requires a
fresh preview. An `unknown` result means the server could not verify the
deletion. Check Toshl before retrying a partial or unknown deletion.
[Toshl entry delete](https://developer.toshl.com/docs/entries/delete/)

### `update_entry`

With writes enabled, pass the Toshl `entry_id` and a `changes` object.
For example, this changes the description and adds one Tag.

```json
{
  "entry_id": "42",
  "changes": {
    "description": "Groceries for the weekend",
    "add_tag_ids": ["44"]
  }
}
```

Supply `amount`, `date`, `currency`, `account_id`, `category_id`, or
`description` as needed. Use a positive amount and a date in `YYYY-MM-DD`
format. Use an empty description to clear it. Add Tags with `add_tag_ids`,
remove specific Tags with `remove_tag_ids`, or set `clear_tags` to `true`
to remove all Tags. The server validates new references and retains existing
values for omitted fields. When the Entry or Account uses a different currency,
Toshl can recalculate the exchange rate for the new currency pair.

The tool updates one recurring Occurrence. Use the dedicated Transfer workflow
for linked Entries. Toshl controls which updates it accepts for bank-synced
Entries. The tool returns `updated` with the affected Entry ID when the Toshl
response confirms the requested changes. If the Entry already has those values,
the tool returns `unchanged`. On a `conflict`, review the `before`, `proposed`,
and available `current` values for each changed field. If the response cannot
confirm the update, the tool returns `unknown`. Check Toshl before retrying.
[Toshl entry update](https://developer.toshl.com/docs/entries/update/)

### `preview_delete_entry` and `delete_entry`

With `TOSHL_ENABLE_WRITES=true`, call `preview_delete_entry` with a Toshl
`entry_id`. It reads the exact Entry and returns its details, `scope`, and
`preview_token`. Scope `occurrence` identifies a single Entry in a Recurring
series. Scope `entry` identifies a standalone Expense or Income. The preview
reads through `entries:r`. Deletion also requires `entries:rw`.

The MCP client shows the preview and collects the user's confirmation before
calling `delete_entry` with the same `entry_id` and `preview_token`. The
server reads the Entry again before submitting the deletion. If it returns
`status: "stale_preview"` with an updated `preview`, show that preview and
collect confirmation again. A missing Entry or one that became a Transfer
also returns `stale_preview`, with a message describing the current state.
If the MCP server restarts, get a fresh preview before continuing.

`status: "deleted"` includes the affected Entry `id`. For an Occurrence,
the server requests `delete=one`. For bank-synced Entries, Toshl decides
whether the deletion is allowed. Use the dedicated Transfer workflow to
remove a Transfer. When `status: "unknown"` is returned, check Toshl before
retrying. The provider API documents the read and deletion as separate
requests, so an unrelated change can occur between them.
[Toshl entry deletion](https://developer.toshl.com/docs/entries/delete/)

### Category and Tag writes

With `TOSHL_ENABLE_WRITES=true`, `create_category` and `create_tag` accept a
`name` and a `kind` of `expense` or `income`. `create_tag` also accepts an
optional `category_id` for a primary Category of the same kind. The tools
return the new Toshl `id` and use the same create reconciliation as
`create_entry`.

Use `update_category` with a `category_id` and `changes` containing `name`.
Use `update_tag` with a `tag_id` and `changes` containing `name`,
`category_id`, or both. For example, to move Tag `42` to primary Category
`43`, pass `{"tag_id": "42", "changes": {"category_id": "43"}}`. The Category
must have the same kind as the Tag. The update preserves the resource ID,
kind, and writable fields that you leave out. If Toshl reports a conflict,
review the `current` values and your `requested` changes before retrying.
If the update reports `status: "unknown"`, check Toshl before retrying.

Grant the token `categories:rw` for Category writes and `tags:rw` for Tag
writes, with read access to any resources being validated or reconciled.
[Toshl Categories](https://developer.toshl.com/docs/categories/)
[Toshl Tags](https://developer.toshl.com/docs/tags/)

### Category and Tag deletion

With `TOSHL_ENABLE_WRITES=true`, call `preview_delete_category` with a
`category_id` or `preview_delete_tag` with a `tag_id`. The preview shows the
classification, affected Entry and Budget counts, coverage limits, and any
blockers. A Category must have no Entries. Budget inclusion and exclusion
references block either deletion. Incomplete coverage blocks deletion too.

The MCP client shows the preview and collects the user's confirmation before
calling the matching `delete_category` or `delete_tag` tool with the same ID
and `preview_token`. The server rechecks the target and the exact sets of
references. If it returns `stale_preview`, the client must show the current
preview, when present, and collect confirmation again. Resolve any blockers
before requesting a new preview. Get a fresh preview after a server restart.

Grant the token `entries:r` and `budgets:r` to check usage, plus `categories:r`
or `tags:r` to read the target. Deletion requires `categories:rw` or `tags:rw`.
`status: "deleted"` means Toshl acknowledged the request with HTTP 204. Check
Toshl before retrying an `unknown` outcome. The provider handles related
updates asynchronously and exposes separate read and delete requests.

A used Tag can be removed after confirmation when the Entry references are
verified and no Budget refers to it. The MCP sends a single Tag deletion. A
live stdio test on an authorized Toshl test account verified that the Tag was
detached and the affected Entry retained its ID and original fields.
[Toshl Category deletion](https://developer.toshl.com/docs/categories/delete/)
[Toshl Tag deletion](https://developer.toshl.com/docs/tags/delete/)

## Requirements

- Python 3.11 or newer
- [uv](https://docs.astral.sh/uv/)
- Toshl Personal Token — generate at **Toshl → Profile → Apps & tokens**

## Installation

The examples below use macOS paths. Install the package once, then configure
each client that should use it.

**1. Install uv** (if not already installed):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**2. Install the package into a dedicated virtualenv:**

With uv:

```bash
uv venv ~/.toshl-mcp
uv pip install --python ~/.toshl-mcp/bin/python toshl-mcp
```

Or with pip:

```bash
python3 -m venv ~/.toshl-mcp
~/.toshl-mcp/bin/pip install toshl-mcp
```

### Codex CLI and IDE

Add the following to `~/.codex/config.toml`, keeping your existing settings:

```toml
[mcp_servers.toshl]
command = "/Users/<your-username>/.toshl-mcp/bin/toshl-mcp"

[mcp_servers.toshl.env]
TOSHL_TOKEN = "<your-toshl-personal-token>"
```

Replace `<your-username>` with your macOS username (run `whoami` to confirm)
and the token placeholder with your Toshl Personal Token. Keep this
configuration in your user directory; it contains your token.

Alternatively, register the same server with the CLI:

```bash
codex mcp add toshl \
  --env TOSHL_TOKEN="<your-toshl-personal-token>" \
  -- "$HOME/.toshl-mcp/bin/toshl-mcp"
```

Choose either the TOML configuration or the CLI command. Both configure the
same server. Codex CLI and the IDE extension share this configuration.
Start a new CLI session or restart the IDE extension after configuring it.

Verify registration:

```bash
codex mcp list
```

Then use `/mcp` in Codex CLI to check that `toshl` is connected. Registration
alone does not verify that the server starts or that the token is valid.

See the [official Codex MCP documentation](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).

### ChatGPT Desktop

For local Codex sessions in ChatGPT Desktop, use the same
`~/.codex/config.toml` configuration shown above. Desktop, Codex CLI, and the
IDE extension share MCP configuration on the same Codex host, so configuring
`toshl` once is sufficient.

To add the server through the Desktop interface instead:

1. Open **Settings → MCP servers → Add server**.
1. Enter `toshl` as the name and select **STDIO**.
1. Set the command to `/Users/<your-username>/.toshl-mcp/bin/toshl-mcp`.
1. Save the server.
1. Ensure the `[mcp_servers.toshl.env]` table in `~/.codex/config.toml`
   contains `TOSHL_TOKEN`, as shown above.
1. Save the TOML file and select **Restart** in the MCP settings.

Use `/mcp` in the composer to check that the server is connected. This setup
provides the local MCP server in the Codex host; ChatGPT web and hosted
Chat/Work conversations use their own plugin connections.

See the [official Desktop MCP documentation](https://learn.chatgpt.com/docs/extend/mcp?surface=app).

### Claude Desktop

Add to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "toshl": {
      "command": "/Users/<your-username>/.toshl-mcp/bin/toshl-mcp",
      "env": {
        "TOSHL_TOKEN": "<your-toshl-personal-token>"
      }
    }
  }
}
```

Replace `<your-username>` with your macOS username (run `whoami` to confirm).
Replace the token placeholder with your Toshl Personal Token, then restart
Claude Desktop.

### Verify the connection

After restarting your client, ask it to use Toshl's `get_categories` tool.
A successful tool response verifies both the MCP connection and Toshl
authentication. The default session exposes all read tools.

If the server fails to start, check the absolute executable path and that
`TOSHL_TOKEN` is set in the client configuration. The server reads environment
variables; installing the package does not configure a token automatically.

## Updating

Upgrade in place — use the same tool you installed with.

With uv:

```bash
uv pip install --python ~/.toshl-mcp/bin/python --upgrade toshl-mcp
```

Or with pip:

```bash
~/.toshl-mcp/bin/pip install --upgrade toshl-mcp
```

Then **restart the MCP server in each client that uses it**: start a new
Codex CLI session, restart the IDE extension, select **Restart** in ChatGPT
Desktop's MCP settings, or restart Claude Desktop. A running server process
keeps the old version until it is restarted.

Check the installed version:

```bash
~/.toshl-mcp/bin/python -c "import toshl_mcp; print(toshl_mcp.__version__)"
```

Compare it against the latest release on
[PyPI](https://pypi.org/project/toshl-mcp/).

Client configuration does not need to change — the path to the executable
stays the same across upgrades.

> **Note:** `uv venv` does not install `pip` into the virtualenv, so
> `~/.toshl-mcp/bin/pip` exists only if you used the pip install path.

## Environment Variables

| Variable              | Required | Default   | Description                                         |
| --------------------- | -------- | --------- | --------------------------------------------------- |
| `TOSHL_TOKEN`         | Yes      | —         | Toshl Personal Token                                |
| `LOG_LEVEL`           | No       | `WARNING` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `TOSHL_ENABLE_WRITES` | No       | `false`   | Set to `true` at startup to expose write tools      |

## Development

### Agent instructions

`CLAUDE.md` is the source of the repository instructions.
`AGENTS.md` is a relative symbolic link to `CLAUDE.md`, so Claude Code and
Codex read the same instructions. Edit `CLAUDE.md` to update both.

### Setup

**1. Install uv** (if not already installed):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**2. Install all dependencies:**

```bash
uv sync --all-groups
```

**3. Install pre-commit hooks:**

```bash
make pre-commit
```

### Make commands

```bash
make install     # install dependencies
make lint        # check code
make lint-fix    # check and auto-fix
make format      # format code
make test        # run tests
make test-cov    # run tests with coverage report
make pre-commit  # run all pre-commit hooks
make dev         # start MCP inspector (requires .env)
make clean       # remove build artifacts and caches
```

> **Note:** `make pre-commit` checks all tracked files, including unstaged changes.

### Testing with MCP Inspector

The MCP Inspector lets you call tools interactively in a browser.

**1. Create a `.env` file** in the project root:

```bash
TOSHL_TOKEN=your-personal-token-here
```

**2. Start the inspector:**

```bash
make dev
```

**3. Open** `http://localhost:6274` in your browser.

**4. Connect** — click **Connect** in the top bar.

**5. Test tools:**

- Click **Tools** in the left sidebar
- Click **List Tools** to see the available tools
- Select a tool (e.g. `get_accounts`), fill in any parameters, click **Run**
